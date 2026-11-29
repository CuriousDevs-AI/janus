"""One interface for every WhatsApp provider.

Everything above an adapter (routing, leads, SLA, the inbox) works on Meta's Cloud API shapes:
outgoing payloads are Cloud API message bodies, and adapters turn incoming webhooks into Cloud
API `value` objects (messages, statuses, message_echoes). An adapter only translates.

Capabilities switch features off for weaker providers instead of failing at send time:
- session: free-form replies inside the 24-hour window
- templates: approved template sends
- media: attachments out
- inbound: customer messages arrive by webhook (two-way inbox)
- reactions, read_receipts, typing
"""

from dataclasses import dataclass, field
from typing import Any, Protocol

from janus_api.whatsapp.schemas import TemplateOut

ALL = frozenset(
    {"session", "templates", "media", "inbound", "reactions", "read_receipts", "typing"}
)


@dataclass(frozen=True)
class Account:
    """What an adapter needs for one number. `secret` is decrypted only for the call."""

    provider: str
    phone_id: str
    waba_id: str
    secret: str
    webhook_secret: str
    config: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Upload:
    data: bytes
    mime: str
    filename: str


@dataclass(frozen=True)
class Sent:
    """The provider's id for the message (None when it did not say) and the payload as sent
    (with any uploaded media id filled in, so a retry does not upload again)."""

    provider_id: str | None
    payload: dict[str, Any]


@dataclass(frozen=True)
class Health:
    status: str = ""
    quality_rating: str = ""
    messaging_limit: str = ""
    display_phone: str = ""
    verified_name: str = ""


class Provider(Protocol):
    name: str
    capabilities: frozenset[str]

    async def send(self, account: Account, payload: dict[str, Any], media: Upload | None) -> Sent:
        """Sends one Cloud API-shaped message. Raises ApiError: status >= 500 means the result
        is unknown (never resent automatically), otherwise it was refused."""
        ...

    async def download_media(
        self, account: Account, media_ref: str
    ) -> tuple[bytes, str, str | None]:
        """(bytes, mime type, sha256 if the provider gives one)."""
        ...

    async def templates(self, account: Account, name: str | None = None) -> list[TemplateOut]: ...

    async def mark_read(self, account: Account, message_id: str, typing: bool) -> None: ...

    async def health(self, account: Account) -> Health: ...

    def inbound(
        self, account: Account, body: bytes, headers: dict[str, str]
    ) -> list[tuple[str, dict[str, Any]]]:
        """Checks the webhook is genuine and returns (field, Cloud API value) pairs, where field
        is 'messages' or 'smb_message_echoes'. Raises ApiError for a forged or broken call."""
        ...
