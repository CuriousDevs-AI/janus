import re
from typing import Any

import httpx

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.whatsapp.schemas import TemplateOut


async def request(
    method: str,
    path: str,
    token: str,
    *,
    params: dict[str, str] | None = None,
    payload: dict[str, object] | None = None,
    content: bytes | None = None,
) -> dict[str, Any]:
    """One Graph API call. `content` is a file's bytes for an upload session Meta opened, which
    takes them raw, with where they start and its own token scheme."""
    version = get_settings().meta_graph_version
    if not version:
        raise ApiError(
            "meta_not_configured",
            "WhatsApp is not configured on this server. Ask your administrator to finish setup.",
            503,
        )
    headers = (
        {"Authorization": f"Bearer {token}"}
        if content is None
        else {"Authorization": f"OAuth {token}", "file_offset": "0"}
    )
    # Fixed official host: credentials can never be sent to a caller-supplied URL.
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            response = await client.request(
                method,
                f"https://graph.facebook.com/{version}/{path}",
                headers=headers,
                params=params,
                json=payload,
                content=content,
            )
    except httpx.RequestError as error:
        raise ApiError(
            "meta_unknown_result", "Meta could not confirm the request result.", 502
        ) from error
    try:
        data = response.json()
    except ValueError as error:
        raise ApiError(
            "meta_unknown_result", "Meta returned an unreadable response.", 502
        ) from error
    if not response.is_success or not isinstance(data, dict) or data.get("error"):
        code = (
            data.get("error", {}).get("code")
            if isinstance(data, dict) and isinstance(data.get("error"), dict)
            else None
        )
        safe_code = str(code) if isinstance(code, int) else "rejected"
        if response.status_code >= 500 or response.status_code < 400:
            raise ApiError("meta_unknown_result", "Meta could not confirm the result.", 502)
        raise ApiError(
            f"meta_{safe_code}",
            f"Meta rejected the request ({safe_code}). Check your account and credentials.",
            422,
        )
    return dict(data)


async def templates(waba_id: str, token: str, *, name: str | None = None) -> list[TemplateOut]:
    params = {
        "fields": "name,language,status,components,parameter_format",
        "limit": "100",
        "status": "APPROVED",
    }
    if name:
        params["name"] = name
    data = await request("GET", f"{waba_id}/message_templates", token, params=params)
    output = []
    for item in data.get("data", []):
        if (
            not isinstance(item, dict)
            or item.get("status") != "APPROVED"
            or item.get("parameter_format") == "NAMED"
        ):
            continue
        components = item.get("components", [])
        if not isinstance(components, list) or any(
            not isinstance(c, dict) or c.get("type") not in {"HEADER", "BODY", "FOOTER"}
            for c in components
        ):
            continue
        parts = {c["type"]: c for c in components}
        body = parts.get("BODY", {}).get("text", "")
        header = parts.get("HEADER", {})
        footer = parts.get("FOOTER", {}).get("text", "")
        if header and (header.get("format") != "TEXT" or "{{" in header.get("text", "")):
            continue
        if not isinstance(body, str) or not body or not isinstance(footer, str):
            continue
        positions = sorted({int(n) for n in re.findall(r"\{\{(\d+)\}\}", body)})
        if (
            positions != list(range(1, len(positions) + 1))
            or len(positions) > 20
            or "{{" in re.sub(r"\{\{\d+\}\}", "", body)
        ):
            continue
        if isinstance(item.get("name"), str) and isinstance(item.get("language"), str):
            output.append(
                TemplateOut(
                    name=item["name"],
                    language=item["language"],
                    body=body,
                    header=header.get("text", ""),
                    footer=footer,
                    parameterCount=len(positions),
                )
            )
    return output


MAX_MEDIA_BYTES = 32 * 1024 * 1024
# Meta serves media from these hosts only; the token is never sent anywhere else.
MEDIA_HOSTS = (".fbsbx.com", ".whatsapp.net", ".facebook.com", ".fbcdn.net")


async def download_media(media_id: str, token: str) -> tuple[bytes, str, str | None]:
    """The file for an inbound media id: (bytes, mime type, sha256 Meta reported)."""
    info = await request("GET", media_id, token)
    url = info.get("url")
    size = info.get("file_size")
    if isinstance(size, int) and size > MAX_MEDIA_BYTES:
        raise ApiError("media_too_large", "The file is larger than 32 MB.", 422)
    host = httpx.URL(url).host if isinstance(url, str) and url.startswith("https://") else ""
    if not host or not host.endswith(MEDIA_HOSTS):
        raise ApiError("media_url_invalid", "Meta returned an unexpected media address.", 502)
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=False) as client:
            async with client.stream(
                "GET", str(url), headers={"Authorization": f"Bearer {token}"}
            ) as response:
                if not response.is_success:
                    raise ApiError("media_download_failed", "Meta did not return the file.", 502)
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > MAX_MEDIA_BYTES:
                        raise ApiError("media_too_large", "The file is larger than 32 MB.", 422)
                    chunks.append(chunk)
    except httpx.RequestError as error:
        raise ApiError("media_download_failed", "The file could not be downloaded.", 502) from error
    sha = info.get("sha256")
    return b"".join(chunks), str(info.get("mime_type") or ""), sha if isinstance(sha, str) else None


async def upload_media(phone_id: str, token: str, data: bytes, mime: str, filename: str) -> str:
    """Uploads a file to Meta for sending; returns the media id to put in the message."""
    version = get_settings().meta_graph_version
    if not version:
        raise ApiError("meta_not_configured", "WhatsApp is not configured on this server.", 503)
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=False) as client:
            response = await client.post(
                f"https://graph.facebook.com/{version}/{phone_id}/media",
                headers={"Authorization": f"Bearer {token}"},
                data={"messaging_product": "whatsapp", "type": mime},
                files={"file": (filename or "file", data, mime)},
            )
    except httpx.RequestError as error:
        raise ApiError(
            "media_upload_failed", "The file could not be uploaded to Meta.", 502
        ) from error
    body = response.json() if response.content else {}
    media = body.get("id") if isinstance(body, dict) else None
    if not response.is_success or not isinstance(media, str):
        code = body.get("error", {}).get("code") if isinstance(body, dict) else None
        raise ApiError(
            f"meta_{code}" if isinstance(code, int) else "media_upload_failed",
            "Meta did not accept the file.",
            422,
        )
    return media


async def exchange_code(app_id: str, app_secret: str, code: str) -> str:
    """Embedded Signup: the one-time code from Meta's popup → the business's access token."""
    version = get_settings().meta_graph_version
    if not version:
        raise ApiError("meta_not_configured", "WhatsApp is not configured on this server.", 503)
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            response = await client.get(
                f"https://graph.facebook.com/{version}/oauth/access_token",
                params={"client_id": app_id, "client_secret": app_secret, "code": code},
            )
    except httpx.RequestError as error:
        raise ApiError("code_exchange_failed", "Meta could not be reached.", 502) from error
    data = response.json() if response.content else {}
    token = data.get("access_token") if isinstance(data, dict) else None
    if not response.is_success or not isinstance(token, str) or not token:
        raise ApiError(
            "code_exchange_failed",
            "Meta did not accept the sign-in. Close the window and connect again.",
            422,
        )
    return token
