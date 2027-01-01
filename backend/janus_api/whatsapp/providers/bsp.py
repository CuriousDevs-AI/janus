"""Adapters for numbers that stay on a WhatsApp provider (BSP).

Facts come from each provider's public API docs (checked Nov 2026; see
docs/plans/customer-chats.md). Each adapter turns that provider's webhooks into Cloud API shapes
and sends Cloud API-shaped messages its own way. Hosts are fixed per provider (WATI's per-account
host must be on wati.io), so an API key is never sent anywhere else.

Inbound authenticity:
- 360dialog, Gupshup, DoubleTick: a secret header that Janus registers with the provider.
- AiSensy, Interakt: HMAC-SHA256 signature with the secret from their dashboard.
- WATI: no header or signature is offered; the unguessable callback address is the secret.

Limits stated honestly through capabilities:
- AiSensy sends media only from a public link, which private chat files are not: no media out.
- Interakt's public API sends templates only and has no template list: inbound only here;
  replies are sent from Interakt.
"""

import hashlib
import hmac
import json
import uuid
from typing import Any
from urllib.parse import urlsplit

import httpx

from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.whatsapp.providers.base import Account, Health, Sent, Upload
from janus_api.whatsapp.providers.cloud import parse_cloud_webhook
from janus_api.whatsapp.schemas import TemplateOut

SECRET_HEADER = "x-janus-webhook-secret"
MAX_MEDIA = 32 * 1024 * 1024


async def call(
    method: str,
    url: str,
    headers: dict[str, str],
    *,
    json_body: object = None,
    data: dict[str, str] | None = None,
    files: dict[str, tuple[str, bytes, str]] | None = None,
    params: dict[str, str] | None = None,
) -> Any:
    """One provider request. 5xx and lost answers mean 'unknown' (never resent automatically);
    4xx means refused, with the provider's own reason kept short."""
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
            response = await client.request(
                method, url, headers=headers, json=json_body, data=data, files=files, params=params
            )
    except httpx.RequestError as error:
        raise ApiError("provider_unknown_result", "The provider did not answer.", 502) from error
    try:
        body = response.json() if response.content else {}
    except ValueError:
        body = {}
    if response.status_code == 429:
        raise ApiError("meta_130429", "The provider asked to slow down.", 422)
    if response.status_code >= 500:
        raise ApiError("provider_unknown_result", "The provider could not confirm.", 502)
    if response.status_code in (401, 403):
        raise ApiError("provider_auth_failed", "The provider refused the API key.", 422)
    if not response.is_success:
        raise ApiError("provider_rejected", f"The provider refused ({response.status_code}).", 422)
    return body


async def fetch(url: str, headers: dict[str, str], hosts: tuple[str, ...]) -> tuple[bytes, str]:
    """Downloads a file from one of the provider's own hosts, at most 32 MB."""
    host = (urlsplit(url).hostname or "").lower()
    if not url.startswith("https://") or not host.endswith(hosts):
        raise ApiError("media_url_invalid", "The provider gave an unexpected file address.", 502)
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=False) as client:
            async with client.stream("GET", url, headers=headers) as response:
                if not response.is_success:
                    raise ApiError("media_download_failed", "The file could not be fetched.", 502)
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > MAX_MEDIA:
                        raise ApiError("media_too_large", "The file is larger than 32 MB.", 422)
                    chunks.append(chunk)
                mime = response.headers.get("content-type", "").split(";")[0]
    except httpx.RequestError as error:
        raise ApiError("media_download_failed", "The file could not be fetched.", 502) from error
    return b"".join(chunks), mime


def check_header(account: Account, headers: dict[str, str]) -> None:
    supplied = headers.get(SECRET_HEADER, "")
    if not supplied or not hmac.compare_digest(supplied, account.webhook_secret):
        raise ApiError("invalid_signature", "Invalid webhook secret.", 401)


def check_hmac(secret: str, body: bytes, supplied: str) -> None:
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    supplied = supplied.removeprefix("sha256=")
    if not supplied or not hmac.compare_digest(expected, supplied.lower()):
        raise ApiError("invalid_signature", "Invalid webhook signature.", 401)


def as_json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError as error:
        raise ApiError("invalid_payload", "The webhook is not JSON.", 422) from error


def seconds(value: object) -> str:
    """Provider timestamps (seconds, milliseconds or ISO text) as Cloud API's seconds string."""
    from datetime import datetime

    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        number = int(value)
        return str(number // 1000 if number > 10**11 else number)
    if isinstance(value, str) and value:
        try:
            return str(int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()))
        except ValueError:
            pass
    return str(int(now().timestamp()))


def digits(value: object) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def messages_value(items: list[dict[str, Any]], names: dict[str, str]) -> dict[str, Any]:
    return {
        "messages": items,
        "contacts": [{"wa_id": k, "profile": {"name": v}} for k, v in names.items() if v],
    }


TYPE_MAP = {
    "text": "text",
    "image": "image",
    "video": "video",
    "audio": "audio",
    "voice": "audio",
    "ptt": "audio",
    "document": "document",
    "file": "document",
    "sticker": "sticker",
    "location": "location",
}


def media_item(kind: str, ref: str, caption: str, filename: str = "") -> dict[str, Any]:
    part: dict[str, Any] = {"id": ref}
    if caption:
        part["caption"] = caption
    if filename:
        part["filename"] = filename
    return {"type": kind, kind: part}


def template_parts(payload: dict[str, Any]) -> tuple[str, str, list[str]]:
    template = payload.get("template", {})
    params: list[str] = []
    for component in template.get("components", []) if isinstance(template, dict) else []:
        if isinstance(component, dict) and component.get("type") == "body":
            params = [str(p.get("text", "")) for p in component.get("parameters", [])]
    language = template.get("language", {}) if isinstance(template, dict) else {}
    return (
        str(template.get("name", "")) if isinstance(template, dict) else "",
        str(language.get("code", "")) if isinstance(language, dict) else "",
        params,
    )


def numbered(body: str) -> tuple[str, int]:
    """A template body with {{name}} placeholders as {{1}}, {{2}} … and how many there are."""
    import re

    names: list[str] = []

    def swap(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in names:
            names.append(key)
        return "{{" + str(names.index(key) + 1) + "}}"

    return re.sub(r"\{\{\s*([^}]+?)\s*\}\}", swap, body), len(names)


# ---------------------------------------------------------------------------------------------
# 360dialog: Cloud API on waba-v2.360dialog.io with a D360-API-KEY per number.


class Dialog360:
    name = "360dialog"
    capabilities = frozenset(
        {"session", "templates", "media", "inbound", "reactions", "read_receipts", "typing"}
    )
    BASE = "https://waba-v2.360dialog.io"

    def _h(self, account: Account) -> dict[str, str]:
        return {"D360-API-KEY": account.secret}

    async def send(self, account: Account, payload: dict[str, Any], media: Upload | None) -> Sent:
        payload = dict(payload)
        kind = str(payload.get("type", ""))
        part = payload.get(kind)
        if media is not None and isinstance(part, dict) and not part.get("id"):
            uploaded = await call(
                "POST",
                f"{self.BASE}/media",
                self._h(account),
                data={"messaging_product": "whatsapp"},
                files={"file": (media.filename or "file", media.data, media.mime)},
            )
            if not isinstance(uploaded, dict) or not isinstance(uploaded.get("id"), str):
                raise ApiError("media_upload_failed", "360dialog did not accept the file.", 422)
            payload[kind] = {**part, "id": uploaded["id"]}
        body = await call("POST", f"{self.BASE}/messages", self._h(account), json_body=payload)
        sent = body.get("messages") if isinstance(body, dict) else None
        provider_id = (
            sent[0].get("id")
            if isinstance(sent, list) and sent and isinstance(sent[0], dict)
            else None
        )
        return Sent(provider_id if isinstance(provider_id, str) else None, payload)

    async def download_media(
        self, account: Account, media_ref: str
    ) -> tuple[bytes, str, str | None]:
        info = await call("GET", f"{self.BASE}/{media_ref}", self._h(account))
        url = str(info.get("url", "")).replace("\\/", "/") if isinstance(info, dict) else ""
        # 360dialog serves Meta's file through its own host (the link lives five minutes).
        url = url.replace("https://lookaside.fbsbx.com", self.BASE, 1)
        data, mime = await fetch(url, self._h(account), ("waba-v2.360dialog.io",))
        sha = info.get("sha256") if isinstance(info, dict) else None
        return data, str(info.get("mime_type") or mime), sha if isinstance(sha, str) else None

    async def templates(self, account: Account, name: str | None = None) -> list[TemplateOut]:
        body = await call(
            "GET", f"{self.BASE}/message_templates", self._h(account), params={"limit": "100"}
        )
        return cloud_templates(body.get("data", []) if isinstance(body, dict) else [], name)

    async def mark_read(self, account: Account, message_id: str, typing: bool) -> None:
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id,
        }
        if typing:
            payload["typing_indicator"] = {"type": "text"}
        await call("POST", f"{self.BASE}/messages", self._h(account), json_body=payload)

    async def health(self, account: Account) -> Health:
        await call("GET", f"{self.BASE}/message_templates", self._h(account), params={"limit": "1"})
        return Health()

    async def set_webhook(self, account: Account, url: str) -> None:
        await call(
            "POST",
            f"{self.BASE}/v1/configs/webhook",
            self._h(account),
            json_body={"url": url, "headers": {SECRET_HEADER: account.webhook_secret}},
        )

    def inbound(
        self, account: Account, body: bytes, headers: dict[str, str]
    ) -> list[tuple[str, dict[str, Any]]]:
        check_header(account, headers)
        payload = as_json(body)
        if not isinstance(payload, dict):
            raise ApiError("invalid_payload", "The webhook is not an object.", 422)
        return parse_cloud_webhook(payload, "", "")


def cloud_templates(items: list[Any], name: str | None) -> list[TemplateOut]:
    """Approved text templates from a Cloud API-style list."""
    out = []
    for item in items:
        if not isinstance(item, dict) or item.get("status") != "APPROVED":
            continue
        if name and item.get("name") != name:
            continue
        parts = {
            str(c.get("type", "")).upper(): c
            for c in item.get("components", [])
            if isinstance(c, dict)
        }
        body = str(parts.get("BODY", {}).get("text", ""))
        header = parts.get("HEADER", {})
        if not body or (header and header.get("format", "TEXT") != "TEXT"):
            continue
        out.append(
            TemplateOut(
                name=str(item.get("name", "")),
                language=str(item.get("language", "")),
                body=body,
                header=str(header.get("text", "")) if header else "",
                footer=str(parts.get("FOOTER", {}).get("text", "")),
                parameterCount=len(set(__import__("re").findall(r"\{\{(\d+)\}\}", body))),
            )
        )
    return out


# ---------------------------------------------------------------------------------------------
# Gupshup partner API (v3, Cloud API shapes). apiKey is the app token (sk_…), appId the app.


class Gupshup:
    name = "gupshup"
    capabilities = frozenset(
        {"session", "templates", "media", "inbound", "reactions", "read_receipts", "typing"}
    )
    BASE = "https://partner.gupshup.io/partner/app"

    def _base(self, account: Account) -> str:
        app = account.config.get("app_id", "")
        if not app:
            raise ApiError("provider_config_missing", "Enter the Gupshup app id.", 422)
        return f"{self.BASE}/{app}"

    def _h(self, account: Account) -> dict[str, str]:
        return {"Authorization": account.secret}

    async def send(self, account: Account, payload: dict[str, Any], media: Upload | None) -> Sent:
        payload = dict(payload)
        kind = str(payload.get("type", ""))
        part = payload.get(kind)
        if media is not None and isinstance(part, dict) and not part.get("id"):
            uploaded = await call(
                "POST",
                f"{self._base(account)}/media",
                self._h(account),
                data={"file_type": media.mime},
                files={"file": (media.filename or "file", media.data, media.mime)},
            )
            media_id = uploaded.get("mediaId") if isinstance(uploaded, dict) else None
            if not isinstance(media_id, str):
                raise ApiError("media_upload_failed", "Gupshup did not accept the file.", 422)
            payload[kind] = {**part, "id": media_id}
        body = await call(
            "POST", f"{self._base(account)}/v3/message", self._h(account), json_body=payload
        )
        sent = body.get("messages") if isinstance(body, dict) else None
        provider_id = (
            sent[0].get("id")
            if isinstance(sent, list) and sent and isinstance(sent[0], dict)
            else None
        )
        return Sent(provider_id if isinstance(provider_id, str) else None, payload)

    async def download_media(
        self, account: Account, media_ref: str
    ) -> tuple[bytes, str, str | None]:
        # Inbound media carries Gupshup's own download link; keep using the app token.
        data, mime = await fetch(media_ref, self._h(account), (".gupshup.io",))
        return data, mime, None

    async def templates(self, account: Account, name: str | None = None) -> list[TemplateOut]:
        body = await call(
            "GET",
            f"{self._base(account)}/template/list",
            self._h(account),
            params={"pageNo": "1", "pageSize": "100", "templateStatus": "APPROVED"},
        )
        items = body.get("templates", []) if isinstance(body, dict) else []
        out = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or (name and item.get("elementName") != name):
                continue
            text = str(item.get("data", ""))
            out.append(
                TemplateOut(
                    name=str(item.get("elementName", "")),
                    language=str(item.get("languageCode", "")),
                    body=text,
                    parameterCount=len(set(__import__("re").findall(r"\{\{(\d+)\}\}", text))),
                )
            )
        return out

    async def mark_read(self, account: Account, message_id: str, typing: bool) -> None:
        payload: dict[str, Any] = {
            "type": "message-event",
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id,
        }
        if typing:
            payload["typing_indicator"] = {"type": "text"}
        await call("POST", f"{self._base(account)}/v1/event", self._h(account), json_body=payload)

    async def health(self, account: Account) -> Health:
        await self.templates(account)
        return Health()

    async def set_webhook(self, account: Account, url: str) -> None:
        await call(
            "POST",
            f"{self._base(account)}/subscription",
            self._h(account),
            data={
                "url": url,
                "version": "3",
                "modes": "MESSAGE,SENT,DELIVERED,READ,FAILED",
                "tag": "janus",
                "meta": json.dumps({SECRET_HEADER: account.webhook_secret}),
            },
        )

    def inbound(
        self, account: Account, body: bytes, headers: dict[str, str]
    ) -> list[tuple[str, dict[str, Any]]]:
        check_header(account, headers)
        payload = as_json(body)
        if not isinstance(payload, dict):
            raise ApiError("invalid_payload", "The webhook is not an object.", 422)
        values = parse_cloud_webhook(payload, "", "")
        for _, value in values:
            # Media comes with Gupshup's link; use it as the file's reference.
            for item in value.get("messages", []) or []:
                kind = item.get("type") if isinstance(item, dict) else None
                part = item.get(kind) if isinstance(kind, str) else None
                if isinstance(part, dict) and isinstance(part.get("url"), str):
                    part["id"] = part["url"]
            for status in value.get("statuses", []) or []:
                if isinstance(status, dict):
                    status["timestamp"] = seconds(status.get("timestamp"))
                    # Sending answered with Gupshup's own id; the update names it as gs_id, and
                    # WhatsApp's id beside it (none when Gupshup itself could not send).
                    status.setdefault("id", status.get("gs_id"))
                    status["sent_as"] = status.get("gs_id")
        return values


# ---------------------------------------------------------------------------------------------
# WATI (V3 API) on the account's own *.wati.io host, Bearer token.


class Wati:
    name = "wati"
    capabilities = frozenset({"session", "templates", "media", "inbound", "typing"})

    def _base(self, account: Account) -> str:
        host = account.config.get("api_host", "")
        if not host:
            raise ApiError("provider_config_missing", "Enter your WATI API address.", 422)
        return f"{host}/api/ext/v3"

    def _h(self, account: Account) -> dict[str, str]:
        return {"Authorization": f"Bearer {account.secret.removeprefix('Bearer ').strip()}"}

    async def _template_names(self, account: Account, name: str) -> list[str]:
        body = await call(
            "GET",
            f"{self._base(account)}/messageTemplates",
            self._h(account),
            params={"page_number": "1", "page_size": "100"},
        )
        for item in body.get("templates", []) if isinstance(body, dict) else []:
            if isinstance(item, dict) and item.get("name") == name:
                return [
                    str(p.get("name"))
                    for p in item.get("custom_params", []) or []
                    if isinstance(p, dict)
                ]
        return []

    async def send(self, account: Account, payload: dict[str, Any], media: Upload | None) -> Sent:
        to = digits(payload.get("to"))
        kind = str(payload.get("type", ""))
        if kind == "text":
            text = payload.get("text", {})
            body = await call(
                "POST",
                f"{self._base(account)}/conversations/messages/text",
                self._h(account),
                json_body={
                    "target": to,
                    "text": text.get("body", "") if isinstance(text, dict) else "",
                },
            )
        elif kind == "template":
            name, _, params = template_parts(payload)
            names = await self._template_names(account, name)
            local = str(payload.get("biz_opaque_callback_data") or uuid.uuid4())
            body = await call(
                "POST",
                f"{self._base(account)}/messageTemplates/send",
                self._h(account),
                json_body={
                    "template_name": name,
                    "broadcast_name": "janus",
                    "recipients": [
                        {
                            "phone_number": to,
                            "local_message_id": local,
                            "custom_params": [
                                {"name": names[i] if i < len(names) else str(i + 1), "value": v}
                                for i, v in enumerate(params)
                            ],
                        }
                    ],
                },
            )
            if isinstance(body, dict) and body.get("errors"):
                raise ApiError("provider_rejected", "WATI refused the template.", 422)
            # WATI answers templates without a message id; statuses carry our local id.
            return Sent(f"local:{local}", payload)
        elif media is not None and kind in ("image", "video", "audio", "document"):
            part = payload.get(kind, {})
            body = await call(
                "POST",
                f"{self._base(account)}/conversations/messages/file",
                self._h(account),
                data={
                    "target": to,
                    "caption": str(part.get("caption", "")) if isinstance(part, dict) else "",
                },
                files={"file": (media.filename or "file", media.data, media.mime)},
            )
        else:
            raise ApiError("provider_unsupported", "WATI cannot send that from Janus.", 422)
        message = body.get("message") if isinstance(body, dict) else None
        provider_id = message.get("id") if isinstance(message, dict) else None
        return Sent(str(provider_id) if provider_id else None, payload)

    async def download_media(
        self, account: Account, media_ref: str
    ) -> tuple[bytes, str, str | None]:
        host = account.config.get("api_host", "")
        data, mime = await fetch(
            f"{self._base(account)}/conversations/messages/file/{media_ref}",
            self._h(account),
            ((urlsplit(host).hostname or ".wati.io"),),
        )
        return data, mime, None

    async def templates(self, account: Account, name: str | None = None) -> list[TemplateOut]:
        body = await call(
            "GET",
            f"{self._base(account)}/messageTemplates",
            self._h(account),
            params={"page_number": "1", "page_size": "100"},
        )
        out = []
        for item in body.get("templates", []) if isinstance(body, dict) else []:
            if not isinstance(item, dict) or str(item.get("status", "")).upper() != "APPROVED":
                continue
            if name and item.get("name") != name:
                continue
            text, count = numbered(str(item.get("body", "")))
            language = item.get("language_option", {})
            out.append(
                TemplateOut(
                    name=str(item.get("name", "")),
                    language=str(language.get("value", "en"))
                    if isinstance(language, dict)
                    else "en",
                    body=text,
                    parameterCount=count,
                )
            )
        return out

    async def mark_read(self, account: Account, message_id: str, typing: bool) -> None:
        return None  # WATI offers no read receipt call.

    async def health(self, account: Account) -> Health:
        await self.templates(account)
        return Health()

    def inbound(
        self, account: Account, body: bytes, headers: dict[str, str]
    ) -> list[tuple[str, dict[str, Any]]]:
        event = as_json(body)
        if not isinstance(event, dict):
            raise ApiError("invalid_payload", "The webhook is not an object.", 422)
        kind = str(event.get("eventType", ""))
        if kind == "message" and not event.get("owner"):
            sender = digits(event.get("waId"))
            item_type = TYPE_MAP.get(str(event.get("type", "text")).lower(), "unknown")
            ident = str(event.get("whatsappMessageId") or event.get("id") or "")
            base: dict[str, Any] = {
                "id": ident,
                "from": sender,
                "timestamp": seconds(event.get("timestamp")),
            }
            text = str(event.get("text") or "")
            if item_type == "text":
                base.update({"type": "text", "text": {"body": text}})
            elif item_type in ("image", "video", "audio", "document", "sticker"):
                base.update(media_item(item_type, str(event.get("id", "")), text))
            else:
                base.update({"type": "text", "text": {"body": text or f"[{item_type}]"}})
            if event.get("replyContextId"):
                base["context"] = {"id": str(event["replyContextId"])}
            return [
                ("messages", messages_value([base], {sender: str(event.get("senderName") or "")}))
            ]
        status = {
            "sentMessageDELIVERED_v2": "delivered",
            "sentMessageDELIVERED": "delivered",
            "sentMessageREAD_v2": "read",
            "sentMessageREAD": "read",
            "sessionMessageFailed": "failed",
            "templateMessageFailed": "failed",
        }.get(kind)
        if status is None:
            return []
        item: dict[str, Any] = {
            "id": str(event.get("id") or event.get("whatsappMessageId") or ""),
            "status": status,
            "timestamp": seconds(event.get("timestamp")),
        }
        if event.get("localMessageId"):
            item["biz_opaque_callback_data"] = str(event["localMessageId"])
            if not event.get("id"):
                item["id"] = f"local:{event['localMessageId']}"
        if status == "failed":
            item["errors"] = [
                {"code": event.get("failedCode") or 0, "title": str(event.get("failedDetail", ""))}
            ]
        return [("messages", {"statuses": [item]})]


# ---------------------------------------------------------------------------------------------
# DoubleTick: its own message API; raw key in Authorization; sender number in every call.


class DoubleTick:
    name = "doubletick"
    capabilities = frozenset({"session", "templates", "media", "inbound"})
    BASE = "https://public.doubletick.io"

    def _h(self, account: Account) -> dict[str, str]:
        return {"Authorization": account.secret}

    async def send(self, account: Account, payload: dict[str, Any], media: Upload | None) -> Sent:
        to = digits(payload.get("to"))
        sender = account.config.get("phone", "")
        message_id = str(uuid.uuid4())
        kind = str(payload.get("type", ""))
        common = {"to": to, "from": sender, "messageId": message_id}
        if kind == "text":
            text = payload.get("text", {})
            await call(
                "POST",
                f"{self.BASE}/whatsapp/message/text",
                self._h(account),
                json_body={
                    **common,
                    "content": {"text": text.get("body", "") if isinstance(text, dict) else ""},
                },
            )
        elif kind == "template":
            name, language, params = template_parts(payload)
            await call(
                "POST",
                f"{self.BASE}/whatsapp/message/template",
                self._h(account),
                json_body={
                    "messages": [
                        {
                            **common,
                            "content": {
                                "templateName": name,
                                "language": language,
                                "templateData": {"body": {"placeholders": params}},
                            },
                        }
                    ]
                },
            )
        elif media is not None and kind in ("image", "video", "audio", "document"):
            uploaded = await call(
                "POST",
                f"{self.BASE}/media/upload",
                self._h(account),
                files={"file": (media.filename or "file", media.data, media.mime)},
            )
            url = uploaded.get("mediaUrl") if isinstance(uploaded, dict) else None
            if not isinstance(url, str):
                raise ApiError("media_upload_failed", "DoubleTick did not accept the file.", 422)
            part = payload.get(kind, {})
            content: dict[str, Any] = {"mediaUrl": url}
            if isinstance(part, dict) and part.get("caption"):
                content["caption"] = part["caption"]
            if kind == "document":
                content["filename"] = media.filename or "document"
            await call(
                "POST",
                f"{self.BASE}/whatsapp/message/{kind}",
                self._h(account),
                json_body={**common, "content": content},
            )
        else:
            raise ApiError("provider_unsupported", "DoubleTick cannot send that from Janus.", 422)
        # DoubleTick takes our own message id, so statuses can be matched without its reply.
        return Sent(message_id, payload)

    async def download_media(
        self, account: Account, media_ref: str
    ) -> tuple[bytes, str, str | None]:
        data, mime = await fetch(media_ref, self._h(account), (".doubletick.io",))
        return data, mime, None

    async def templates(self, account: Account, name: str | None = None) -> list[TemplateOut]:
        params = {"status": "APPROVED", "wabaPhoneNumbers": account.config.get("phone", "")}
        if name:
            params["name"] = name
        body = await call("GET", f"{self.BASE}/v2/templates", self._h(account), params=params)
        items = body if isinstance(body, list) else []
        return cloud_templates(
            [
                {**i, "status": str(i.get("status", "")).upper()}
                for i in items
                if isinstance(i, dict)
            ],
            name,
        )

    async def mark_read(self, account: Account, message_id: str, typing: bool) -> None:
        return None

    async def health(self, account: Account) -> Health:
        await self.templates(account)
        return Health()

    async def set_webhook(self, account: Account, url: str) -> None:
        await call(
            "POST",
            f"{self.BASE}/v2/webhook/register",
            self._h(account),
            json_body={
                "name": "Janus",
                "url": url,
                "method": "POST",
                "wabaNumbers": [account.config.get("phone", "")],
                "webhookEvents": ["MESSAGE_RECEIVED", "MESSAGE_STATUS_UPDATE"],
                "headers": {SECRET_HEADER: account.webhook_secret},
            },
        )

    def inbound(
        self, account: Account, body: bytes, headers: dict[str, str]
    ) -> list[tuple[str, dict[str, Any]]]:
        check_header(account, headers)
        event = as_json(body)
        if not isinstance(event, dict):
            raise ApiError("invalid_payload", "The webhook is not an object.", 422)
        message = event.get("message")
        if isinstance(message, dict) and event.get("from"):
            sender = digits(event.get("from"))
            kind = TYPE_MAP.get(str(message.get("type", "TEXT")).lower(), "unknown")
            item: dict[str, Any] = {
                "id": str(event.get("messageId") or event.get("dtMessageId") or ""),
                "from": sender,
                "timestamp": seconds(event.get("receivedAt")),
            }
            if kind == "text":
                item.update({"type": "text", "text": {"body": str(message.get("text", ""))}})
            elif kind in ("image", "video", "audio", "document", "sticker") and message.get("url"):
                item.update(
                    media_item(
                        kind,
                        str(message["url"]),
                        str(message.get("caption") or ""),
                        str(message.get("fileName") or ""),
                    )
                )
            elif kind == "location":
                item.update({"type": "location", "location": message})
            else:
                item.update(
                    {"type": "text", "text": {"body": str(message.get("text") or f"[{kind}]")}}
                )
            contact = event.get("contact")
            name = str(contact.get("name", "")) if isinstance(contact, dict) else ""
            return [("messages", messages_value([item], {sender: name}))]
        status = str(event.get("status", "")).lower()
        if event.get("messageId") and status in ("sent", "delivered", "read", "failed"):
            item = {
                "id": str(event["messageId"]),
                "status": status,
                "timestamp": seconds(event.get("statusTimestamp")),
            }
            if status == "failed":
                item["errors"] = [{"code": 0, "title": str(event.get("failMessage", ""))}]
            return [("messages", {"statuses": [item]})]
        return []


# ---------------------------------------------------------------------------------------------
# AiSensy Project API: Cloud API-shaped sends; signed webhooks in AiSensy's own envelope.


class AiSensy:
    name = "aisensy"
    capabilities = frozenset({"session", "templates", "inbound"})
    BASE = "https://apis.aisensy.com/project-apis/v1/project"

    def _base(self, account: Account) -> str:
        project = account.config.get("app_id", "")
        if not project:
            raise ApiError("provider_config_missing", "Enter the AiSensy project id.", 422)
        return f"{self.BASE}/{project}"

    def _h(self, account: Account) -> dict[str, str]:
        return {"X-AiSensy-Project-API-Pwd": account.secret}

    async def send(self, account: Account, payload: dict[str, Any], media: Upload | None) -> Sent:
        if media is not None:
            raise ApiError(
                "provider_unsupported", "AiSensy sends files only from a public link.", 422
            )
        body = await call(
            "POST",
            f"{self._base(account)}/messages",
            self._h(account),
            json_body={k: v for k, v in payload.items() if k != "biz_opaque_callback_data"},
        )
        sent = body.get("messages") if isinstance(body, dict) else None
        provider_id = (
            sent[0].get("id")
            if isinstance(sent, list) and sent and isinstance(sent[0], dict)
            else None
        )
        return Sent(provider_id if isinstance(provider_id, str) else None, payload)

    async def download_media(
        self, account: Account, media_ref: str
    ) -> tuple[bytes, str, str | None]:
        raise ApiError("media_download_failed", "AiSensy files are not fetched yet.", 422)

    async def templates(self, account: Account, name: str | None = None) -> list[TemplateOut]:
        body = await call(
            "GET", f"{self._base(account)}/wa_template/", self._h(account), params={"limit": "100"}
        )
        items = (
            body
            if isinstance(body, list)
            else body.get("data", [])
            if isinstance(body, dict)
            else []
        )
        out = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or str(item.get("status", "")).upper() != "APPROVED":
                continue
            if name and item.get("name") != name:
                continue
            text = str(item.get("text", ""))
            out.append(
                TemplateOut(
                    name=str(item.get("name", "")),
                    language=str(item.get("language", "en")),
                    body=text,
                    parameterCount=int(item.get("total_parameters") or 0),
                )
            )
        return out

    async def mark_read(self, account: Account, message_id: str, typing: bool) -> None:
        return None

    async def health(self, account: Account) -> Health:
        await self.templates(account)
        return Health()

    def inbound(
        self, account: Account, body: bytes, headers: dict[str, str]
    ) -> list[tuple[str, dict[str, Any]]]:
        check_hmac(account.webhook_secret, body, headers.get("x-aisensy-signature", ""))
        envelope = as_json(body)
        if not isinstance(envelope, dict):
            raise ApiError("invalid_payload", "The webhook is not an object.", 422)
        topic = str(envelope.get("topic", ""))
        data = envelope.get("data", {})
        message = data.get("message", {}) if isinstance(data, dict) else {}
        if not isinstance(message, dict):
            return []
        ident = str(message.get("messageId") or message.get("id") or "")
        if topic == "message.sender.user":
            sender = digits(message.get("phone_number"))
            content = message.get("message_content", {})
            content = content if isinstance(content, dict) else {}
            text = str(content.get("text") or content.get("caption") or "")
            kind = TYPE_MAP.get(str(message.get("message_type", "TEXT")).lower(), "unknown")
            label = "" if kind == "text" else f"[{kind}] "
            item: dict[str, Any] = {
                "id": ident,
                "from": sender,
                "timestamp": seconds(message.get("sent_at") or envelope.get("created_at")),
                "type": "text",
                "text": {"body": (label + text).strip() or f"[{kind}]"},
            }
            contact = data.get("contact", {}) if isinstance(data, dict) else {}
            name = str(
                message.get("userName")
                or (contact.get("name") if isinstance(contact, dict) else "")
                or ""
            )
            return [("messages", messages_value([item], {sender: name}))]
        if topic == "message.status.updated":
            status = str(message.get("status", "")).lower()
            if message.get("failed_at"):
                status = "failed"
            if status not in ("sent", "delivered", "read", "failed"):
                return []
            item = {
                "id": ident,
                "status": status,
                "timestamp": seconds(envelope.get("created_at")),
            }
            failure = message.get("failureResponse")
            if status == "failed" and isinstance(failure, dict):
                item["errors"] = [
                    {"code": failure.get("code") or 0, "title": str(failure.get("reason", ""))}
                ]
            return [("messages", {"statuses": [item]})]
        return []


# ---------------------------------------------------------------------------------------------
# Interakt: signed webhooks in, nothing out (its public send API is templates only and it has
# no template list). Replies are sent from Interakt.


class Interakt:
    name = "interakt"
    capabilities = frozenset({"inbound"})

    async def send(self, account: Account, payload: dict[str, Any], media: Upload | None) -> Sent:
        raise ApiError("provider_unsupported", "Reply from Interakt for this number.", 422)

    async def download_media(
        self, account: Account, media_ref: str
    ) -> tuple[bytes, str, str | None]:
        data, mime = await fetch(
            media_ref, {}, (".interakt.ai", ".interakt.shop", ".amazonaws.com")
        )
        return data, mime, None

    async def templates(self, account: Account, name: str | None = None) -> list[TemplateOut]:
        return []

    async def mark_read(self, account: Account, message_id: str, typing: bool) -> None:
        return None

    async def health(self, account: Account) -> Health:
        return Health()  # Interakt has no harmless call to test a key with.

    def inbound(
        self, account: Account, body: bytes, headers: dict[str, str]
    ) -> list[tuple[str, dict[str, Any]]]:
        check_hmac(account.webhook_secret, body, headers.get("interakt-signature", ""))
        event = as_json(body)
        if not isinstance(event, dict) or event.get("type") != "message_received":
            return []
        data = event.get("data", {})
        customer = data.get("customer", {}) if isinstance(data, dict) else {}
        message = data.get("message", {}) if isinstance(data, dict) else {}
        if not isinstance(customer, dict) or not isinstance(message, dict):
            return []
        sender = digits(customer.get("channel_phone_number"))
        kind = TYPE_MAP.get(str(message.get("message_content_type", "text")).lower(), "unknown")
        item: dict[str, Any] = {
            "id": str(message.get("id", "")),
            "from": sender,
            "timestamp": seconds(message.get("received_at_utc")),
        }
        text = str(message.get("message") or "")
        if kind in ("image", "video", "audio", "document") and message.get("media_url"):
            item.update(media_item(kind, str(message["media_url"]), text))
        else:
            item.update({"type": "text", "text": {"body": text or f"[{kind}]"}})
        traits = customer.get("traits", {})
        name = str(traits.get("name", "")) if isinstance(traits, dict) else ""
        return [("messages", messages_value([item], {sender: name}))]
