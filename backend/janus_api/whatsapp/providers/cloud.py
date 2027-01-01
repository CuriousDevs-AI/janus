"""Meta's WhatsApp Cloud API, directly (the company's own app token) or through Embedded Signup
(our Tech Provider app). Every other adapter speaks to the rest of Janus in these shapes."""

import hashlib
import hmac
import json
from typing import Any

from janus_api.core.errors import ApiError
from janus_api.whatsapp import meta
from janus_api.whatsapp.providers.base import ALL, Account, Health, Sent, Upload
from janus_api.whatsapp.schemas import TemplateOut

# Webhook fields we act on: customer messages and statuses, what the phone app sends and had,
# news about the account and its templates.
NUMBER_FIELDS = {"messages", "smb_message_echoes", "history", "smb_app_state_sync"}
FIELDS = {
    "messages",
    "smb_message_echoes",
    "history",
    "smb_app_state_sync",
    "account_update",
    "message_template_status_update",
    "message_template_quality_update",
    "template_category_update",
}


def parse_cloud_webhook(
    payload: dict[str, Any], waba_id: str, phone_id: str
) -> list[tuple[str, dict[str, Any]]]:
    """The (field, value) pairs for this number from a Cloud API webhook body."""
    if payload.get("object") != "whatsapp_business_account":
        raise ApiError("invalid_payload", "Expected a WhatsApp Business Account webhook.", 422)
    entries = payload.get("entry", [])
    if not isinstance(entries, list):
        raise ApiError("invalid_payload", "Invalid WhatsApp entries.", 422)
    out: list[tuple[str, dict[str, Any]]] = []
    for entry in entries:
        if not isinstance(entry, dict) or (waba_id and entry.get("id") != waba_id):
            continue
        for change in entry.get("changes", []) if isinstance(entry.get("changes"), list) else []:
            if not isinstance(change, dict) or change.get("field") not in FIELDS:
                continue
            value = change.get("value", {})
            if not isinstance(value, dict):
                continue
            field = str(change["field"])
            if field in NUMBER_FIELDS:
                metadata = value.get("metadata")
                if not isinstance(metadata, dict) or (
                    phone_id and metadata.get("phone_number_id") != phone_id
                ):
                    continue
            out.append((field, value))
    return out


class CloudApi:
    name = "meta"
    capabilities = ALL

    def __init__(self, name: str = "meta") -> None:
        self.name = name

    async def send(self, account: Account, payload: dict[str, Any], media: Upload | None) -> Sent:
        payload = dict(payload)
        kind = str(payload.get("type", ""))
        part = payload.get(kind)
        if media is not None and isinstance(part, dict) and not part.get("id"):
            media_id = await meta.upload_media(
                account.phone_id, account.secret, media.data, media.mime, media.filename
            )
            payload[kind] = {**part, "id": media_id}
        result = await meta.request(
            "POST", f"{account.phone_id}/messages", account.secret, payload=payload
        )
        sent = result.get("messages", [])
        provider_id = None
        if (
            isinstance(sent, list)
            and sent
            and isinstance(sent[0], dict)
            and isinstance(sent[0].get("id"), str)
            and 1 <= len(sent[0]["id"]) <= 512
        ):
            provider_id = sent[0]["id"]
        return Sent(provider_id, payload)

    async def download_media(
        self, account: Account, media_ref: str
    ) -> tuple[bytes, str, str | None]:
        return await meta.download_media(media_ref, account.secret)

    async def templates(self, account: Account, name: str | None = None) -> list[TemplateOut]:
        return await meta.templates(account.waba_id, account.secret, name=name)

    async def mark_read(self, account: Account, message_id: str, typing: bool) -> None:
        payload: dict[str, object] = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id,
        }
        if typing:
            payload["typing_indicator"] = {"type": "text"}
        await meta.request("POST", f"{account.phone_id}/messages", account.secret, payload=payload)

    async def health(self, account: Account) -> Health:
        data = await meta.request(
            "GET",
            account.phone_id,
            account.secret,
            params={
                "fields": "status,quality_rating,messaging_limit_tier,"
                "display_phone_number,verified_name"
            },
        )
        return Health(
            status=str(data.get("status", "")),
            quality_rating=str(data.get("quality_rating", "")),
            messaging_limit=str(data.get("messaging_limit_tier", "")),
            display_phone=str(data.get("display_phone_number", "")),
            verified_name=str(data.get("verified_name", "")),
        )

    def inbound(
        self, account: Account, body: bytes, headers: dict[str, str]
    ) -> list[tuple[str, dict[str, Any]]]:
        signature = (
            "sha256=" + hmac.new(account.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        )
        if not hmac.compare_digest(
            signature.encode(), headers.get("x-hub-signature-256", "").encode()
        ):
            raise ApiError("invalid_signature", "Invalid WhatsApp signature.", 401)
        try:
            payload = json.loads(body)
        except ValueError as error:
            raise ApiError("invalid_payload", "The webhook is not JSON.", 422) from error
        if not isinstance(payload, dict):
            raise ApiError("invalid_payload", "The webhook is not an object.", 422)
        return parse_cloud_webhook(payload, account.waba_id, account.phone_id)
