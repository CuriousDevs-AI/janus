"""Channel provider contract — one implementation per channel/provider pair.

Used for template management (submitting templates to Meta, syncing their status). Messages
themselves go out through the chat queue (whatsapp_messages and whatsapp/worker.py). The
sandbox provider simulates every real provider so these flows are testable without credentials.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class SubmitResult:
    provider_template_id: str
    status: str  # PENDING, APPROVED, REJECTED …


@dataclass(frozen=True)
class SendResult:
    provider_message_id: str
    status: str  # accepted, sent, delivered, failed


@dataclass(frozen=True)
class UploadResult:
    handle: str  # resumable-upload handle or media id


@dataclass(frozen=True)
class TemplateSync:
    provider_template_id: str
    name: str
    language: str
    status: str
    category: str | None
    quality_score: str | None
    rejection_reason: str | None
    components: dict[str, Any] | None


class ChannelProvider(Protocol):
    """Contract every channel adapter must implement."""

    async def submit_template(
        self,
        *,
        connection_token: str,
        waba_id: str,
        name: str,
        language: str,
        category: str,
        components: list[dict[str, Any]],
        parameter_format: str,
    ) -> SubmitResult: ...

    async def edit_template(
        self,
        *,
        connection_token: str,
        provider_template_id: str,
        components: list[dict[str, Any]],
        parameter_format: str,
    ) -> SubmitResult: ...

    async def delete_template(
        self,
        *,
        connection_token: str,
        provider_template_id: str,
        waba_id: str,
        name: str,
    ) -> None: ...

    async def sync_templates(
        self,
        *,
        connection_token: str,
        waba_id: str,
    ) -> list[TemplateSync]: ...

    async def upload_media(
        self,
        *,
        connection_token: str,
        app_id: str,
        file_bytes: bytes,
        content_type: str,
        filename: str,
    ) -> UploadResult: ...

    async def send(
        self,
        *,
        connection_token: str,
        phone_number_id: str,
        payload: dict[str, Any],
    ) -> SendResult: ...

    async def parse_webhook(
        self, *, body: bytes, signature: str, secret: str
    ) -> dict[str, Any]: ...
