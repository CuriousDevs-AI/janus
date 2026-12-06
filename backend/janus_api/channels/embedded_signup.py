"""WhatsApp Embedded Signup — code exchange for a business token (C2).

Enabled only when META_APP_ID, META_APP_SECRET and META_ES_CONFIG_ID are set.
The customer clicks "Connect with Facebook", Meta returns a code, the server
exchanges it for a business token then stores the WABA, phone numbers, token
and webhook subscription.
"""

from __future__ import annotations

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.whatsapp.meta import request


def is_embedded_signup_enabled() -> bool:
    s = get_settings()
    return bool(
        getattr(s, "meta_app_id", "") and s.meta_secret and getattr(s, "meta_es_config_id", "")
    )


def get_embedded_signup_config() -> dict:
    s = get_settings()
    if not is_embedded_signup_enabled():
        raise ApiError(
            "embedded_signup_unavailable",
            "Embedded Signup is not configured. Set META_APP_ID, META_APP_SECRET, "
            "and META_ES_CONFIG_ID.",
            503,
        )
    return {
        "appId": getattr(s, "meta_app_id", ""),
        "configId": getattr(s, "meta_es_config_id", ""),
    }


async def exchange_code(code: str) -> dict:
    """Exchange the Embedded Signup code for a business token + WABA info."""
    s = get_settings()
    app_id = getattr(s, "meta_app_id", "")
    app_secret = s.meta_secret
    if not app_id or not app_secret:
        raise ApiError("embedded_signup_unavailable", "Meta app not configured.", 503)

    # OAuth exchange: code → access token
    # Using a system token to call the access_token endpoint
    version = s.meta_graph_version or "v21.0"
    import httpx

    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        resp = await client.get(
            f"https://graph.facebook.com/{version}/oauth/access_token",
            params={
                "client_id": app_id,
                "client_secret": app_secret,
                "code": code,
            },
        )
        if not resp.is_success:
            raise ApiError("code_exchange_failed", "Meta rejected the authorization code.", 422)
        data = resp.json()

    access_token = data.get("access_token", "")
    if not access_token:
        raise ApiError("code_exchange_failed", "No access token in Meta's response.", 422)

    # Fetch the shared WABAs for this business
    waba_data = await request(
        "GET",
        "debug_token",
        access_token,
        params={"input_token": access_token},
    )

    granular_scopes = waba_data.get("data", {}).get("granular_scopes", [])
    waba_ids: list[str] = []
    for scope in granular_scopes:
        if isinstance(scope, dict) and scope.get("scope") == "whatsapp_business_management":
            waba_ids.extend(scope.get("target_ids", []))

    phone_numbers: list[dict] = []
    waba_id = ""
    for wid in waba_ids:
        waba_id = str(wid)
        phones = await request(
            "GET",
            f"{waba_id}/phone_numbers",
            access_token,
            params={"fields": "id,display_phone_number,verified_name,quality_rating"},
        )
        for p in phones.get("data", []):
            if isinstance(p, dict):
                phone_numbers.append(
                    {
                        "id": p.get("id", ""),
                        "displayPhone": p.get("display_phone_number", ""),
                        "verifiedName": p.get("verified_name", ""),
                        "qualityRating": p.get("quality_rating", ""),
                    }
                )

    return {
        "accessToken": access_token,
        "wabaId": waba_id,
        "phoneNumbers": phone_numbers,
    }
