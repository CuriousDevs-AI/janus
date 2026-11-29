"""Replies from Chats for mailboxes connected by IMAP, Microsoft 365 or Gmail.

The message is the same one SMTP sends (email.build: our Message-ID, In-Reply-To, References, the
List-Unsubscribe pair), so threading works the same whichever way the mailbox is connected.
For a signed-in mailbox the account's secret is its refresh token; an access token is fetched
when needed and kept in memory until shortly before it expires. Microsoft may hand back a new
refresh token; the old one keeps working (Microsoft does not revoke it), and the worker's next
sync stores the new one.
"""

import hashlib
import time
from typing import Any

from janus_api.core.errors import ApiError
from janus_api.plugins.providers import gmail, microsoft
from janus_api.plugins.providers.mail_oauth import Tokens
from janus_api.whatsapp.providers.base import Account, Health, Sent, Upload
from janus_api.whatsapp.providers.email import EmailSmtp, build

_ACCESS: dict[str, tuple[str, float]] = {}


async def access_token(provider: str, refresh_token: str) -> str:
    key = hashlib.sha256(f"{provider}:{refresh_token}".encode()).hexdigest()
    cached = _ACCESS.get(key)
    if cached and cached[1] > time.time() + 120:
        return cached[0]
    tokens: Tokens = await (
        microsoft.refresh(refresh_token)
        if provider == "microsoft"
        else gmail.refresh(refresh_token)
    )
    _ACCESS[key] = (tokens.access_token, time.time() + tokens.expires_in)
    if len(_ACCESS) > 500:
        _ACCESS.pop(next(iter(_ACCESS)))
    return tokens.access_token


SIGNED_IN = ("microsoft", "gmail")


def way(account: Account) -> str:
    """forwarding | imap_smtp | microsoft | gmail (provider_config["email_provider"])."""
    return account.config.get("email_provider") or "forwarding"


class EmailAccount(EmailSmtp):
    """The one email provider. Forwarding and IMAP inboxes send by their own SMTP server; a
    Microsoft 365 or Gmail inbox sends through its provider's API with the signed-in account."""

    name = "email"

    async def send(self, account: Account, payload: dict[str, Any], media: Upload | None) -> Sent:
        kind = way(account)
        if kind not in SIGNED_IN:
            return await super().send(account, payload, media)
        message = build(account, payload, media).as_bytes()
        token = await access_token(kind, account.secret)
        if kind == "microsoft":
            await microsoft.send_mime(token, message)
        else:
            thread = (
                await gmail.thread_of(token, str(payload["in_reply_to"]))
                if payload.get("in_reply_to")
                else None
            )
            await gmail.send(token, message, thread)
        return Sent(str(payload["message_id"]), payload)

    async def health(self, account: Account) -> Health:
        kind = way(account)
        if kind not in SIGNED_IN:
            return await super().health(account)
        token = await access_token(kind, account.secret)
        if kind == "microsoft":
            address, name = await microsoft.me(token)
        else:
            address, _ = await gmail.profile(token)
            name = account.config.get("from_name", "")
        if address != account.config.get("from_address", "").lower():
            raise ApiError(
                "provider_auth_failed",
                f"The sign-in now belongs to {address}, not this inbox. Sign in again.",
                422,
            )
        return Health(display_phone=address, verified_name=name)
