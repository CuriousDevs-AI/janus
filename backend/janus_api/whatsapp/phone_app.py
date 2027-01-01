"""Numbers that stay on the WhatsApp Business app (coexistence), and Meta's news about an account.

After such a number is connected, Meta gives 24 hours to ask once for its contacts and once for
its past chats (POST /{number}/smb_app_data); otherwise the number must be taken off and connected
again. The worker asks (`sync_once`), so a slow answer from Meta never holds up connecting, and
the answers come as webhooks:

- `history`: up to 180 days of chats, in pieces. The phone also holds family and friends, so only
  chats with people already in the CRM are kept. They never make a lead, never alert anyone and
  never count as waiting for an answer. Everything else is dropped unread.
- `smb_app_state_sync`: the phone's address book. A customer in the CRM without a name gets it.

`account_update` is Meta's word on the account itself: taken away from Janus, deleted, restricted,
switched off, or back again. The number says so in Plugins and Chats instead of going quiet.

https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-business-app-users
https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/history
https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/account_update
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.core.errors import ApiError, ProcessingError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm.crm_workspace import ensure_default_crm
from janus_api.crm.models import Contact, Lead
from janus_api.crm.service import normalize_phone
from janus_api.sources.models import SourceConnection
from janus_api.whatsapp import identity, meta, providers
from janus_api.whatsapp.models import ChatMedia, Message, WhatsAppConnection

ASK_WITHIN = timedelta(hours=24)
RETRY = timedelta(minutes=15)
# In the order Meta asks for: the address book first, then the chats.
STEPS = (("contacts", "smb_app_state_sync"), ("history", "history"))
HISTORY_OFF = 2593109
TOO_LATE = (
    "Meta did not take the request for this number's contacts and past chats within 24 hours. "
    "On the phone open WhatsApp Business → Settings → Account → Business Platform and disconnect, "
    "then connect the number again here."
)


def start(row: WhatsAppConnection) -> None:
    """A number just connected that stays on the phone: ask Meta for its data, soon."""
    row.phone_sync = {"contacts": "due", "history": "due", "since": now().isoformat()}
    row.phone_sync_at = now()


async def sync_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Asks Meta for one number's contacts and past chats. Each may be asked once only, so what
    Meta accepted is never asked again."""
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_whatsapp_phone_sync()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=int(claim.tenant_id))
        row = await db.get(WhatsAppConnection, int(claim.id))
        if row is None:
            return True
        state = dict(row.phone_sync or {})
        token = providers.account_for(row).secret
        for step, kind in STEPS:
            if state.get(step) not in ("due", "unsure"):
                continue
            try:
                await meta.request(
                    "POST",
                    f"{row.phone_number_id}/smb_app_data",
                    token,
                    payload={"messaging_product": "whatsapp", "sync_type": kind},
                )
            except ApiError as error:
                if error.status >= 500:
                    state[step] = "unsure"  # It may have been taken.
                state["error"] = error.code
                break  # The address book comes first; both are tried again later.
            state[step] = "asked"
            state.pop("error", None)
        waiting = [step for step, _ in STEPS if state.get(step) in ("due", "unsure")]
        if not waiting:
            row.phone_sync_at = None
        elif now() - datetime.fromisoformat(state["since"]) < ASK_WITHIN:
            row.phone_sync_at = now() + RETRY
        else:
            row.phone_sync_at = None
            refused = [step for step in waiting if state[step] == "due"]
            for step in waiting:
                state[step] = "late" if state[step] == "due" else "asked"
            if refused and row.plugin_connection_id is not None:
                from janus_api.plugins.providers.meta_leads import mark_attention

                await mark_attention(db, row.plugin_connection_id, None, TOO_LATE)
        row.phone_sync = state
    return True


# ── What the phone had ─────────────────────────────────────────────────────────────────────────


def _phone(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    digits = "".join(ch for ch in value if ch.isdigit())
    try:
        return normalize_phone("+" + digits) if digits else None
    except ProcessingError:
        return None


def _rows(value: object) -> list[dict[str, Any]]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


async def _known(db: AsyncSession, tenant_id: int, phones: set[str]) -> dict[str, Contact]:
    if not phones:
        return {}
    found = await db.scalars(
        select(Contact).where(Contact.tenant_id == tenant_id, Contact.phone_e164.in_(phones))
    )
    return {c.phone_e164: c for c in found if c.phone_e164}


async def apply_contacts(db: AsyncSession, tenant_id: int, value: dict[str, Any]) -> None:
    """Names from the phone's address book, for customers who have none."""
    names: dict[str, str] = {}
    for item in _rows(value.get("state_sync")):
        contact = item.get("contact")
        if item.get("action") != "add" or not isinstance(contact, dict):
            continue  # Removed from the phone: the CRM keeps its customer.
        phone = _phone(contact.get("phone_number"))
        ident = identity.user_id(contact.get("user_id"))
        if ident and await identity.by_user_id(db, tenant_id, ident):
            # A customer who hid their number, and the phone's address book has it.
            await identity.find(db, tenant_id, phone, ident)
        name = str(contact.get("full_name") or contact.get("first_name") or "").strip()
        if phone and name and "\x00" not in name:
            names[phone] = name[:160]
    for phone, contact in (await _known(db, tenant_id, set(names))).items():
        if not contact.name.strip():
            contact.name = names[phone]


async def apply_history(db: AsyncSession, row: WhatsAppConnection, value: dict[str, Any]) -> None:
    """One piece of the phone's past chats. Pieces may come twice or out of order."""
    about = value.get("metadata")
    business = _phone(about.get("display_phone_number")) if isinstance(about, dict) else None
    business = business or _phone(row.display_phone)
    # Pieces arrive together: each waits its turn to change the progress.
    await db.refresh(row, with_for_update=True)
    state = dict(row.phone_sync or {})
    threads: list[tuple[str | None, str | None, list[dict[str, Any]]]] = []
    for piece in _rows(value.get("history")):
        if any(e.get("code") == HISTORY_OFF for e in _rows(piece.get("errors"))):
            state["history"] = "off"  # The business chose not to share them.
            continue
        where = piece.get("metadata")
        progress = where.get("progress") if isinstance(where, dict) else None
        if isinstance(progress, int) and 0 <= progress <= 100:
            state["progress"] = max(progress, int(state.get("progress") or 0))
            state["history"] = "done" if state["progress"] == 100 else "asked"
        for thread in _rows(piece.get("threads")):
            context = thread.get("context")
            phone = _phone(thread.get("id")) or (
                _phone(context.get("wa_id")) if isinstance(context, dict) else None
            )
            ident = identity.user_id(context.get("user_id") if isinstance(context, dict) else None)
            items = _rows(thread.get("messages")) + _rows(thread.get("message_echoes"))
            if (phone or ident) and items:
                threads.append((phone, ident, items))
    for phone, ident, messages in threads:
        customer = await identity.find(db, row.tenant_id, phone, ident)
        if customer is not None:
            await _file_chat(db, row, customer, messages, business)
    row.phone_sync = state
    await db.flush()


SENT_STATUS = {
    "SENT": "sent",
    "DELIVERED": "delivered",
    "READ": "read",
    "PLAYED": "read",
    "ERROR": "failed",
}
PLACEHOLDER = "media_placeholder"


async def _file_chat(
    db: AsyncSession,
    row: WhatsAppConnection,
    contact: Contact,
    messages: list[dict[str, Any]],
    business: str | None,
) -> None:
    from janus_api.whatsapp.ingest import preview, read_content
    from janus_api.whatsapp.routing import CLOSED_STAGES
    from janus_api.whatsapp.service import get_or_create_conversation

    thread = await get_or_create_conversation(db, row.tenant_id, row.connection_id, contact.id)
    empty = not await db.scalar(
        select(func.count()).select_from(Message).where(Message.conversation_id == thread.id)
    )
    ids = [m["id"] for m in messages if isinstance(m.get("id"), str) and 1 <= len(m["id"]) <= 512]
    have = {
        m.provider_id: m
        for m in await db.scalars(
            select(Message).where(
                Message.connection_id == row.connection_id, Message.provider_id.in_(ids)
            )
        )
    }
    newest: tuple[datetime, str | None] | None = None
    for item in messages:
        ident, stamp, kind = item.get("id"), str(item.get("timestamp", "")), item.get("type")
        if ident not in ids or not stamp.isdigit() or kind in ("reaction", "revoke", "edit"):
            continue
        try:
            at = min(datetime.fromtimestamp(int(stamp), UTC), now())
        except (ValueError, OverflowError, OSError):
            continue
        earlier = have.get(str(ident))
        if earlier is not None and (earlier.kind != PLACEHOLDER or kind == PLACEHOLDER):
            continue
        shown, body, media = read_content(item)
        if kind == PLACEHOLDER:
            body = "[A file from the phone. WhatsApp shares only files of the last 14 days.]"
        body = body.replace("\x00", "")
        media_row = None
        if media is not None:
            media_row = ChatMedia(
                tenant_id=row.tenant_id,
                conversation_id=thread.id,
                direction="inbound",
                provider_media_id=media["id"],
                mime_type=media["mime"],
                filename=media["filename"],
                sha256=media["sha256"],
                status="pending",
            )
            db.add(media_row)
            await db.flush()
        if earlier is not None:  # The file behind a placeholder came later.
            earlier.kind, earlier.body, earlier.payload = shown, body[:12000], item
            earlier.media_id = media_row.id if media_row else None
            continue
        ours = business is not None and _phone(item.get("from")) == business
        context = item.get("history_context")
        said = str(context.get("status", "")).upper() if isinstance(context, dict) else ""
        message = Message(
            tenant_id=row.tenant_id,
            connection_id=row.connection_id,
            conversation_id=thread.id,
            direction="outbound" if ours else "inbound",
            kind=shown,
            body=body[:12000],
            payload=item,
            provider_id=ident,
            status=SENT_STATUS.get(said, "unknown") if ours else "received",
            source="phone" if ours else "janus",
            created_at=at,
            media_id=media_row.id if media_row else None,
        )
        db.add(message)
        have[str(ident)] = message
        if newest is None or at > newest[0]:
            newest = (at, preview(shown, body))
    if newest is not None and (empty or newest[0] > thread.last_message_at):
        thread.last_message_at, thread.last_message_body = newest
    if thread.lead_id is None:
        crm_id = row.crm_id or await ensure_default_crm(db, row.tenant_id, 0)
        lead = await db.scalar(
            select(Lead)
            .where(
                Lead.contact_id == contact.id,
                Lead.crm_id == crm_id,
                Lead.stage.not_in(CLOSED_STAGES),
            )
            .order_by(Lead.id.desc())
            .limit(1)
        )
        if lead is not None:
            thread.lead_id, thread.crm_id = lead.id, lead.crm_id
    await db.flush()


# ── Meta's word on the account ─────────────────────────────────────────────────────────────────

# The number stops working in Janus until it is connected again (or Meta gives it back).
STOPPED = {
    "PARTNER_REMOVED": "This number was disconnected from Janus in WhatsApp. Connect it again to "
    "keep chatting from here.",
    "PARTNER_APP_UNINSTALLED": "Janus was removed from this WhatsApp account in Meta Business "
    "Suite. Connect the number again to keep chatting from here.",
    "ACCOUNT_DELETED": "This WhatsApp Business Account was deleted in Meta. Connect a number on "
    "another account.",
    "ACCOUNT_OFFBOARDED": "WhatsApp moved to another phone or was set up again, so Meta paused "
    "this number. Finish setting up WhatsApp Business on the phone, or connect the number again.",
    "DISABLE": "Meta has switched this WhatsApp account off for breaking its rules. Ask for a "
    "review in Meta Business Suite → Account quality.",
}
WARNED = {
    "ACCOUNT_RESTRICTION": "Meta has restricted this WhatsApp account, so some messages may not "
    "go out. See Meta Business Suite → Account quality.",
    "ACCOUNT_VIOLATION": "Meta says this WhatsApp account broke its rules. See Meta Business "
    "Suite → Account quality before it is restricted.",
    "SCHEDULE_FOR_DISABLE": "Meta will switch this WhatsApp account off unless you act. See Meta "
    "Business Suite → Account quality.",
}
BACK = {"ACCOUNT_RECONNECTED", "REINSTATE"}


def account_of(entry: dict[str, Any], value: dict[str, Any]) -> str:
    """The WhatsApp Business Account the news is about: partner events name it inside, where the
    entry may carry the partner's own id; the others name it only on the entry."""
    info = value.get("waba_info")
    inside = info.get("waba_id") if isinstance(info, dict) else None
    return str(inside or entry.get("id") or "")


async def apply_account_update(
    db: AsyncSession, tenant_id: int, waba_id: str, value: dict[str, Any], sent: object = None
) -> None:
    from janus_api.core.config import get_settings
    from janus_api.plugins.providers.meta_leads import mark_attention
    from janus_api.plugins.service import sync_number
    from janus_api.whatsapp.routing import notify

    news = str(value.get("event", ""))
    if news == "DISABLED_UPDATE":
        ban = value.get("ban_info")
        news = str(ban.get("waba_ban_state", "")) if isinstance(ban, dict) else ""
    info = value.get("waba_info")
    app = info.get("partner_app_id") if isinstance(info, dict) else None
    if app and str(app) != get_settings().meta_app_id:
        return  # Another app was removed, not Janus.
    words = STOPPED.get(news) or WARNED.get(news)
    if words is None and news not in BACK:
        return
    rows = (
        await db.execute(
            select(WhatsAppConnection, SourceConnection)
            .join(SourceConnection, SourceConnection.id == WhatsAppConnection.connection_id)
            .where(
                WhatsAppConnection.tenant_id == tenant_id,
                WhatsAppConnection.waba_id == waba_id,
                WhatsAppConnection.provider.in_(("meta", "meta_es")),
                SourceConnection.status != "disconnected",
            )
        )
    ).all()
    for row, source in rows:
        connected = row.webhook_verified_at
        if isinstance(sent, int) and connected and sent < int(connected.timestamp()):
            continue  # Late news from before the number was connected (again).
        if connected is None:
            continue
        plugin_id = row.plugin_connection_id
        if words is None:
            source.status = "connected"
        elif news in STOPPED:
            source.status = "available"
            row.phone_sync_at = None
        await db.flush()
        await sync_number(db, row)
        await db.flush()
        if plugin_id is not None and words is not None:
            await mark_attention(db, plugin_id, None, words)
        record(
            db,
            "whatsapp.account_news",
            tenant_id=tenant_id,
            details={"connection_id": row.connection_id, "event": news},
        )
        if words is not None:
            who = {row.fallback_user_id, source.owner_id} - {None}
            notify(
                tenant_id,
                [int(w) for w in who if w is not None],
                {
                    "title": f"WhatsApp {row.label or row.display_phone} needs you",
                    "body": words,
                    "url": "/plugins?workspace=business",
                    "tag": f"whatsapp-account-{row.connection_id}",
                },
            )
