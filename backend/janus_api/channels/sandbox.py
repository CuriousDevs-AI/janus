"""Sandbox channel provider — simulates every real provider for end-to-end testing.

Behaves like the real provider: returns ids, delays approvals, rejects when told
to, and can be driven by test code to simulate any status sequence. Going live
means swapping the provider, not changing any flow code.
"""

from __future__ import annotations

import json
import secrets
from typing import Any

from janus_api.channels.provider import (
    SendResult,
    SubmitResult,
    TemplateSync,
    UploadResult,
)

_template_store: dict[str, dict[str, Any]] = {}
_message_store: dict[str, dict[str, Any]] = {}
_rejection_names: set[str] = set()
_pending_webhooks: list[dict[str, Any]] = []


def sandbox_reset() -> None:
    _template_store.clear()
    _message_store.clear()
    _rejection_names.clear()
    _pending_webhooks.clear()


def sandbox_reject_name(name: str) -> None:
    _rejection_names.add(name)


def sandbox_drain_webhooks() -> list[dict[str, Any]]:
    hooks = list(_pending_webhooks)
    _pending_webhooks.clear()
    return hooks


def sandbox_trigger_template_status(
    waba_id: str, template_name: str, status: str, reason: str | None = None
) -> None:
    _pending_webhooks.append(
        {
            "field": "message_template_status_update",
            "value": {
                "event": "APPROVED" if status == "APPROVED" else "REJECTED",
                "message_template_id": _template_store.get(f"{waba_id}:{template_name}", {}).get(
                    "id", "0"
                ),
                "message_template_name": template_name,
                "message_template_language": _template_store.get(
                    f"{waba_id}:{template_name}", {}
                ).get("language", "en"),
                "reason": reason,
            },
        }
    )


def sandbox_trigger_message_status(message_id: str, status: str) -> None:
    msg = _message_store.get(message_id, {})
    _pending_webhooks.append(
        {
            "field": "messages",
            "value": {
                "statuses": [
                    {
                        "id": message_id,
                        "status": status,
                        "timestamp": "1700000000",
                        "recipient_id": msg.get("to", ""),
                    }
                ],
            },
        }
    )


class SandboxProvider:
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
    ) -> SubmitResult:
        tid = f"sandbox_{secrets.token_hex(8)}"
        status = "REJECTED" if name in _rejection_names else "PENDING"
        _template_store[f"{waba_id}:{name}"] = {
            "id": tid,
            "name": name,
            "language": language,
            "category": category,
            "status": status,
            "components": components,
            "parameter_format": parameter_format,
        }
        if status == "REJECTED":
            sandbox_trigger_template_status(
                waba_id, name, "REJECTED", "Sandbox: name is in rejection list"
            )
        else:
            sandbox_trigger_template_status(waba_id, name, "APPROVED")
        return SubmitResult(provider_template_id=tid, status=status)

    async def edit_template(
        self,
        *,
        connection_token: str,
        provider_template_id: str,
        components: list[dict[str, Any]],
        parameter_format: str,
    ) -> SubmitResult:
        for key, tpl in _template_store.items():
            if tpl["id"] == provider_template_id:
                tpl["components"] = components
                tpl["status"] = "PENDING"
                parts = key.split(":", 1)
                if len(parts) == 2:
                    sandbox_trigger_template_status(parts[0], parts[1], "APPROVED")
                break
        return SubmitResult(provider_template_id=provider_template_id, status="PENDING")

    async def delete_template(
        self,
        *,
        connection_token: str,
        provider_template_id: str,
        waba_id: str,
        name: str,
    ) -> None:
        _template_store.pop(f"{waba_id}:{name}", None)

    async def sync_templates(
        self,
        *,
        connection_token: str,
        waba_id: str,
    ) -> list[TemplateSync]:
        results: list[TemplateSync] = []
        for key, tpl in _template_store.items():
            if key.startswith(f"{waba_id}:"):
                results.append(
                    TemplateSync(
                        provider_template_id=tpl["id"],
                        name=tpl["name"],
                        language=tpl["language"],
                        status=tpl["status"],
                        category=tpl.get("category"),
                        quality_score=None,
                        rejection_reason=None,
                        components=tpl.get("components"),
                    )
                )
        return results

    async def upload_media(
        self,
        *,
        connection_token: str,
        app_id: str,
        file_bytes: bytes,
        content_type: str,
        filename: str,
    ) -> UploadResult:
        return UploadResult(handle=f"sandbox_media_{secrets.token_hex(8)}")

    async def send(
        self,
        *,
        connection_token: str,
        phone_number_id: str,
        payload: dict[str, Any],
    ) -> SendResult:
        mid = f"wamid.sandbox_{secrets.token_hex(12)}"
        _message_store[mid] = {
            "to": payload.get("to", ""),
            "type": payload.get("type", ""),
        }
        sandbox_trigger_message_status(mid, "sent")
        sandbox_trigger_message_status(mid, "delivered")
        return SendResult(provider_message_id=mid, status="accepted")

    async def parse_webhook(self, *, body: bytes, signature: str, secret: str) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(body)
        return data
