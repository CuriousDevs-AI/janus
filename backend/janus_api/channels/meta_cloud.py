"""Meta Cloud API (WhatsApp) channel provider."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from janus_api.channels.provider import (
    SendResult,
    SubmitResult,
    TemplateSync,
    UploadResult,
)
from janus_api.core.errors import ApiError
from janus_api.whatsapp.meta import request


class MetaCloudProvider:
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
        payload: dict[str, object] = {
            "name": name,
            "language": language,
            "category": category.upper(),
            "components": components,
            "parameter_format": parameter_format.upper(),
        }
        result = await request(
            "POST", f"{waba_id}/message_templates", connection_token, payload=payload
        )
        return SubmitResult(
            provider_template_id=str(result.get("id", "")),
            status=str(result.get("status", "PENDING")),
        )

    async def edit_template(
        self,
        *,
        connection_token: str,
        provider_template_id: str,
        components: list[dict[str, Any]],
        parameter_format: str,
    ) -> SubmitResult:
        payload: dict[str, object] = {
            "components": components,
            "parameter_format": parameter_format.upper(),
        }
        result = await request("POST", provider_template_id, connection_token, payload=payload)
        return SubmitResult(
            provider_template_id=provider_template_id,
            status=str(result.get("status", "PENDING")),
        )

    async def delete_template(
        self,
        *,
        connection_token: str,
        provider_template_id: str,
        waba_id: str,
        name: str,
    ) -> None:
        await request(
            "DELETE",
            f"{waba_id}/message_templates",
            connection_token,
            params={"name": name},
        )

    async def sync_templates(
        self,
        *,
        connection_token: str,
        waba_id: str,
    ) -> list[TemplateSync]:
        params = {
            "fields": (
                "id,name,language,status,category,quality_score,rejected_reason,components,"
                "parameter_format"
            ),
            "limit": "250",
        }
        data = await request("GET", f"{waba_id}/message_templates", connection_token, params=params)
        results: list[TemplateSync] = []
        for item in data.get("data", []):
            if not isinstance(item, dict):
                continue
            results.append(
                TemplateSync(
                    provider_template_id=str(item.get("id", "")),
                    name=str(item.get("name", "")),
                    language=str(item.get("language", "")),
                    status=str(item.get("status", "")),
                    category=item.get("category"),
                    quality_score=item.get("quality_score", {}).get("score")
                    if isinstance(item.get("quality_score"), dict)
                    else None,
                    rejection_reason=item.get("rejected_reason"),
                    components=item.get("components"),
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
        init = await request(
            "POST",
            f"{app_id}/uploads",
            connection_token,
            payload={
                "file_length": len(file_bytes),
                "file_type": content_type,
                "file_name": filename,
            },
        )
        upload_id = init.get("id", "")
        if not upload_id:
            raise ApiError("meta_upload_failed", "Meta did not return an upload session.", 502)
        result = await request(
            "POST",
            f"{upload_id}",
            connection_token,
            payload=file_bytes,
        )
        handle = result.get("h", "")
        if not handle:
            raise ApiError("meta_upload_failed", "Meta did not return a media handle.", 502)
        return UploadResult(handle=handle)

    async def send(
        self,
        *,
        connection_token: str,
        phone_number_id: str,
        payload: dict[str, Any],
    ) -> SendResult:
        result = await request(
            "POST", f"{phone_number_id}/messages", connection_token, payload=payload
        )
        sent = result.get("messages", [])
        if (
            isinstance(sent, list)
            and sent
            and isinstance(sent[0], dict)
            and isinstance(sent[0].get("id"), str)
        ):
            return SendResult(
                provider_message_id=sent[0]["id"],
                status="accepted",
            )
        raise ApiError("meta_unknown_result", "Meta did not confirm the send.", 502)

    async def parse_webhook(self, *, body: bytes, signature: str, secret: str) -> dict[str, Any]:
        expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(), signature.encode()):
            raise ApiError("invalid_signature", "Invalid WhatsApp signature.", 401)
        data: dict[str, Any] = json.loads(body)
        return data
