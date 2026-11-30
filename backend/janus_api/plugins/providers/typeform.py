"""Typeform as a lead source: sign in, pick forms, Janus registers its own webhook on each.

Docs this follows:
- OAuth 2.0 apps (authorize, token, refresh; access tokens last a week; `offline` gives a
  refresh token and every refresh returns a new one, the old one stops working):
  https://www.typeform.com/developers/get-started/applications/
- Scopes: forms:read (GET /forms, /forms/{id}), webhooks:write (PUT/DELETE
  /forms/{id}/webhooks/{tag}), responses:read (GET /forms/{id}/responses):
  https://www.typeform.com/developers/get-started/scopes/
- Create or update a webhook: PUT /forms/{form_id}/webhooks/{tag} with url, enabled, secret,
  verify_ssl, event_types: https://www.typeform.com/developers/webhooks/reference/create-or-update-webhook/
- Signature: Typeform-Signature = "sha256=" + base64(HMAC-SHA256(secret, raw body)):
  https://www.typeform.com/developers/webhooks/secure-your-webhooks/
- Payload (event_id, event_type form_response, form_response.answers[] with field.ref):
  https://www.typeform.com/developers/webhooks/example-payload/
- Responses API (since/before, newest first; very recent responses may be missing, which is why
  the webhook carries new ones): https://www.typeform.com/developers/responses/reference/retrieve-responses/
- EU Responses Data Center accounts call api.eu.typeform.com; OAuth tokens work on both:
  https://www.typeform.com/developers/get-started/responses-data-center/

Typeform documents no token revoke endpoint, PKCE or fixed retry schedule; Janus deletes its
webhooks on disconnect and forgets the tokens, and the person can remove the app in Typeform.
"""

import asyncio
import base64
import hashlib
import hmac
import re
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.plugins.providers import forms_oauth
from janus_api.plugins.providers.google_sheets import guess

OAUTH = "https://api.typeform.com/oauth"
HOSTS = {"us": "https://api.typeform.com", "eu": "https://api.eu.typeform.com"}
SCOPES = "forms:read webhooks:write responses:read offline"
FORM_ID = re.compile(r"^[A-Za-z0-9]{1,32}$")
BACKFILL_DAYS = 30
# Typeform asks integrations to keep a gentle pace; Janus waits between paged calls.
PACE_SECONDS = 0.6
TARGETS = (
    "name",
    "first_name",
    "last_name",
    "phone",
    "email",
    "company",
    "city",
    "product",
    "requirement",
    "campaign",
)


class TypeformError(Exception):
    def __init__(self, kind: str, status: int = 0):
        super().__init__(kind)
        self.kind, self.status = kind, status


def configured() -> bool:
    s = get_settings()
    return bool(
        s.typeform_client_id.get_secret_value() and s.typeform_client_secret.get_secret_value()
    )


def missing(_: object = None) -> str | None:
    if configured():
        return None
    return (
        "Waiting for setup: this Janus server does not have its Typeform app (client id and "
        "secret) yet."
    )


def redirect_uri() -> str:
    return get_settings().frontend_url.rstrip("/") + "/plugins/connect/typeform"


def authorize_url(state: str) -> str:
    params = {
        "client_id": get_settings().typeform_client_id.get_secret_value(),
        "redirect_uri": redirect_uri(),
        "scope": SCOPES,
        "state": state,
    }
    return f"{OAUTH}/authorize?{urlencode(params)}"


def _client_auth() -> dict[str, str]:
    s = get_settings()
    return {
        "client_id": s.typeform_client_id.get_secret_value(),
        "client_secret": s.typeform_client_secret.get_secret_value(),
    }


async def exchange(code: str) -> dict[str, Any]:
    async with forms_oauth.client() as http:
        response = await http.post(
            f"{OAUTH}/token",
            data={
                **_client_auth(),
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri(),
            },
        )
    tokens = forms_oauth.tokens_of(response)
    if response.status_code != 200 or not tokens.get("access_token"):
        raise ApiError(
            "typeform_sign_in_failed", "Typeform did not accept the sign-in. Start again.", 400
        )
    return tokens


async def refresh(refresh_token: str) -> dict[str, Any]:
    try:
        async with forms_oauth.client() as http:
            response = await http.post(
                f"{OAUTH}/token",
                data={
                    **_client_auth(),
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                },
            )
    except httpx.HTTPError as error:
        raise TypeformError("unavailable") from error
    tokens = forms_oauth.tokens_of(response)
    if response.status_code in (400, 401, 403):
        raise TypeformError("auth", response.status_code)
    if response.status_code != 200 or not tokens.get("access_token"):
        raise TypeformError("unavailable", response.status_code)
    return tokens


def expiry(tokens: dict[str, Any]) -> datetime:
    seconds = tokens.get("expires_in")
    days = 7 * 86400
    return now() + timedelta(seconds=int(seconds) if isinstance(seconds, int) else days)


async def _call(
    method: str,
    token: str,
    region: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
) -> httpx.Response:
    try:
        async with forms_oauth.client() as http:
            response = await http.request(
                method,
                HOSTS.get(region, HOSTS["us"]) + path,
                params=params,
                json=json,
                headers={"Authorization": f"Bearer {token}"},
            )
    except httpx.HTTPError as error:
        raise TypeformError("unavailable") from error
    if response.status_code == 401:
        raise TypeformError("auth", 401)
    if response.status_code == 403:
        raise TypeformError("forbidden", 403)
    if response.status_code == 404:
        raise TypeformError("not_found", 404)
    if response.status_code == 429:
        raise TypeformError("rate_limited", 429)
    if response.status_code >= 400:
        raise TypeformError("unavailable", response.status_code)
    return response


async def forms(token: str, region: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for page in range(1, 6):
        response = await _call(
            "GET", token, region, "/forms", params={"page": page, "page_size": 200}
        )
        data = forms_oauth.tokens_of(response)
        for item in data.get("items") or []:
            if isinstance(item, dict) and FORM_ID.fullmatch(str(item.get("id", ""))):
                out.append({"id": str(item["id"]), "title": str(item.get("title", ""))[:200]})
        if page >= int(data.get("page_count") or 1):
            break
        await asyncio.sleep(PACE_SECONDS)
    return out


def _flatten(fields: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in fields:
        if not isinstance(item, dict):
            continue
        nested = (item.get("properties") or {}).get("fields")
        if isinstance(nested, list):  # question groups and contact-info blocks
            out.extend(_flatten(nested))
            continue
        out.append(item)
    return out


async def form_fields(token: str, region: str, form_id: str) -> dict[str, Any]:
    if not FORM_ID.fullmatch(form_id):
        raise TypeformError("not_found")
    data = forms_oauth.tokens_of(await _call("GET", token, region, f"/forms/{form_id}"))
    fields = [
        {
            "ref": str(f.get("ref") or f.get("id") or "")[:120],
            "title": re.sub(r"\s+", " ", str(f.get("title", "")))[:200],
            "type": str(f.get("type", ""))[:40],
        }
        for f in _flatten(list(data.get("fields") or []))
        if f.get("ref") or f.get("id")
    ]
    hidden = [str(h)[:60] for h in data.get("hidden") or [] if isinstance(h, str)]
    return {"title": str(data.get("title", ""))[:200], "fields": fields, "hidden": hidden}


def suggest(fields: list[dict[str, str]]) -> list[dict[str, str | None]]:
    used: set[str] = set()
    out: list[dict[str, str | None]] = []
    for f in fields:
        target = {"email": "email", "phone_number": "phone"}.get(f["type"]) or guess(f["title"])
        if target in used or target not in TARGETS:
            target = None
        if target:
            used.add(target)
        out.append({**f, "target": target})
    return out


async def put_webhook(
    token: str, region: str, form_id: str, tag: str, url: str, secret: str
) -> None:
    await _call(
        "PUT",
        token,
        region,
        f"/forms/{form_id}/webhooks/{tag}",
        json={
            "url": url,
            "enabled": True,
            "secret": secret,
            "verify_ssl": True,
            "event_types": {"form_response": True},
        },
    )


async def delete_webhook(token: str, region: str, form_id: str, tag: str) -> bool:
    try:
        await _call("DELETE", token, region, f"/forms/{form_id}/webhooks/{tag}")
        return True
    except TypeformError as error:
        return error.kind == "not_found"


async def recent_responses(
    token: str, region: str, form_id: str, days: int = BACKFILL_DAYS, limit: int = 1000
) -> list[dict[str, Any]]:
    """Completed responses of the last `days`, newest first, paged with `before`."""
    since = (now() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    items: list[dict[str, Any]] = []
    before: str | None = None
    while len(items) < limit:
        params: dict[str, Any] = {
            "page_size": 200,
            "since": since,
            "response_type": "completed",
        }
        if before:
            params["before"] = before
        data = forms_oauth.tokens_of(
            await _call("GET", token, region, f"/forms/{form_id}/responses", params=params)
        )
        page = [i for i in data.get("items") or [] if isinstance(i, dict)]
        items.extend(page)
        if len(page) < 200:
            break
        before = str(page[-1].get("token") or "")
        if not before:
            break
        await asyncio.sleep(PACE_SECONDS)
    return items[:limit]


def verify(secret: str, body: bytes, header: str) -> bool:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    expected = "sha256=" + base64.b64encode(digest).decode()
    return hmac.compare_digest(expected.encode(), header.strip().encode())


def answer_value(answer: dict[str, Any]) -> str:
    kind = answer.get("type")
    value = answer.get(str(kind)) if isinstance(kind, str) else None
    if kind == "choice" and isinstance(value, dict):
        value = value.get("label") or value.get("other")
    elif kind == "choices" and isinstance(value, dict):
        labels = [str(v) for v in value.get("labels") or []]
        if value.get("other"):
            labels.append(str(value["other"]))
        value = ", ".join(labels)
    elif kind == "boolean" and isinstance(value, bool):
        value = "Yes" if value else "No"
    elif kind == "multi_format" and isinstance(value, dict):
        value = value.get("text") or value.get("transcript")
    elif kind in ("payment", "signature"):
        value = None
    if value is None or isinstance(value, (dict, list)):
        return ""
    return str(value).replace("\x00", "").strip()[:4000]


def shape(response: dict[str, Any], form: dict[str, Any]) -> dict[str, object]:
    """The event Janus keeps for one response: lead fields on top, every answer by its ref."""
    targets = {
        str(c["ref"]): str(c["target"]) for c in form.get("columns") or [] if c.get("target")
    }
    answers: dict[str, str] = {}
    value: dict[str, str] = {}
    for answer in response.get("answers") or []:
        if not isinstance(answer, dict):
            continue
        field = answer.get("field") or {}
        ref = str(field.get("ref") or field.get("id") or "")[:120]
        text = answer_value(answer)
        if not ref or not text:
            continue
        answers[ref] = text
        target = targets.get(ref)
        if target and target not in value:
            value[target] = text
    hidden = {
        str(k)[:60]: str(v)[:500]
        for k, v in (response.get("hidden") or {}).items()
        if isinstance(v, (str, int, float)) and str(v)
    }
    payload: dict[str, object] = {}
    name = value.get("name") or " ".join(
        filter(None, (value.get("first_name"), value.get("last_name")))
    )
    if name:
        payload["name"] = name[:160]
    for key in ("phone", "email", "company", "city", "product"):
        if value.get(key):
            payload[key] = value[key]
    campaign = value.get("campaign") or hidden.get("utm_campaign")
    if campaign:
        payload["campaign"] = campaign[:200]
    details = [value.get("requirement", "")]
    if value.get("product"):
        details.append(f"Product: {value['product']}")
    if value.get("city"):
        details.append(f"City: {value['city']}")
    requirement = " · ".join(d for d in details if d)
    if requirement:
        payload["requirement"] = requirement[:4000]
    payload["answers"] = answers
    payload["hidden"] = hidden
    payload["form_id"] = str(form.get("id", ""))
    payload["form_title"] = str(form.get("title", ""))
    payload["response_id"] = str(response.get("token") or response.get("response_id") or "")
    payload["submitted_at"] = str(response.get("submitted_at") or "")
    payload["source_detail"] = f"Typeform: {form.get('title') or form.get('id')}"
    return payload


def receipt_key(response_token: str) -> str:
    return "typeform:" + hashlib.sha256(response_token.encode()).hexdigest()
