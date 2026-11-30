"""Sign in with Google Workspace or Microsoft Entra ID (OpenID Connect, authorization code).

Janus uses its own OAuth clients (JANUS_GOOGLE_CLIENT_ID / JANUS_MICROSOFT_CLIENT_ID, the same ones
the plugins use), with one more redirect URI registered on each: {frontend_url}/sso/callback.
Without them the company's settings say so, and nothing pretends to work.

The ID token comes straight from the provider's token endpoint over TLS, in exchange for the code
and Janus's client secret, so (OpenID Connect Core 3.1.3.7) its issuer is checked by the TLS
connection itself; Janus still checks the issuer, audience, expiry and the nonce it sent, and that
the person belongs to the company's directory: Google's `hd` (Workspace domain) or Entra's `tid`.
"""

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError

GOOGLE_AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
MICROSOFT_LOGIN = "https://login.microsoftonline.com"


def redirect_uri() -> str:
    return f"{get_settings().frontend_url.rstrip('/')}/sso/callback"


def ready(provider: str) -> bool:
    settings = get_settings()
    if provider == "google":
        return bool(settings.google_client_id and settings.google_client_secret.get_secret_value())
    if provider == "microsoft":
        return bool(
            settings.microsoft_client_id and settings.microsoft_client_secret.get_secret_value()
        )
    return False


def _client(provider: str) -> tuple[str, str]:
    settings = get_settings()
    if provider == "google":
        return settings.google_client_id, settings.google_client_secret.get_secret_value()
    return settings.microsoft_client_id, settings.microsoft_client_secret.get_secret_value()


def authorize_url(
    provider: str,
    *,
    state: str,
    nonce: str,
    login_hint: str,
    domain: str,
    microsoft_tenant_id: str,
) -> str:
    client_id, _ = _client(provider)
    query = {
        "client_id": client_id,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "login_hint": login_hint,
    }
    if provider == "google":
        # Only accounts of this Workspace domain are offered; the token is checked again below.
        query["hd"] = domain
        query["prompt"] = "select_account"
        return f"{GOOGLE_AUTHORIZE}?{urlencode(query)}"
    query["response_mode"] = "query"
    return f"{MICROSOFT_LOGIN}/{microsoft_tenant_id}/oauth2/v2.0/authorize?{urlencode(query)}"


@dataclass
class Identity:
    email: str
    name: str
    subject: str


async def _post_token(url: str, form: dict[str, str]) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(url, data=form, headers={"Accept": "application/json"})
    except httpx.HTTPError as error:
        raise ApiError(
            "sso_unreachable", "Janus could not reach the sign-in provider. Try again.", 502
        ) from error
    if response.status_code != 200:
        raise ApiError(
            "sso_rejected",
            "The sign-in provider did not accept this sign-in. Start again from the sign-in page.",
            401,
        )
    body = response.json()
    if not isinstance(body, dict) or not isinstance(body.get("id_token"), str):
        raise ApiError("sso_rejected", "The sign-in provider sent no identity.", 401)
    return body


def check_claims(
    provider: str,
    id_token: str,
    *,
    nonce: str,
    domain_ok: set[str],
    microsoft_tenant_id: str,
) -> Identity:
    """Checks an ID token received from the provider's token endpoint (see the module notes)."""
    client_id, _ = _client(provider)
    issuer: str | tuple[str, ...] = (
        GOOGLE_ISSUERS if provider == "google" else f"{MICROSOFT_LOGIN}/{microsoft_tenant_id}/v2.0"
    )
    try:
        claims = jwt.decode(
            id_token,
            options={
                "verify_signature": False,
                "verify_aud": True,
                "verify_exp": True,
                "verify_iat": False,
                "verify_iss": True,
                "require": ["exp", "aud", "iss", "sub"],
            },
            audience=client_id,
            issuer=issuer,
            leeway=120,
        )
    except jwt.PyJWTError as error:
        raise ApiError(
            "sso_rejected", "The sign-in provider's identity did not check out.", 401
        ) from error
    if claims.get("nonce") != nonce:
        raise ApiError("sso_rejected", "This sign-in was not started here. Start again.", 401)
    if provider == "google":
        email = str(claims.get("email") or "").casefold()
        if claims.get("email_verified") is not True:
            raise ApiError("sso_rejected", "Google has not verified this email address.", 401)
        if str(claims.get("hd") or "").casefold() not in domain_ok:
            raise ApiError(
                "sso_wrong_directory",
                "That Google account is not part of your company's Google Workspace.",
                403,
            )
    else:
        if str(claims.get("tid") or "") != microsoft_tenant_id:
            raise ApiError(
                "sso_wrong_directory",
                "That Microsoft account is not in your company's Entra directory.",
                403,
            )
        email = str(claims.get("email") or claims.get("preferred_username") or "").casefold()
    if "@" not in email:
        raise ApiError("sso_rejected", "The sign-in provider did not share an email address.", 401)
    return Identity(email=email, name=str(claims.get("name") or ""), subject=str(claims["sub"]))


async def exchange(
    provider: str,
    code: str,
    *,
    nonce: str,
    domain_ok: set[str],
    microsoft_tenant_id: str,
) -> Identity:
    client_id, secret = _client(provider)
    url = (
        GOOGLE_TOKEN
        if provider == "google"
        else f"{MICROSOFT_LOGIN}/{microsoft_tenant_id}/oauth2/v2.0/token"
    )
    body = await _post_token(
        url,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri(),
            "client_id": client_id,
            "client_secret": secret,
        },
    )
    return check_claims(
        provider,
        body["id_token"],
        nonce=nonce,
        domain_ok=domain_ok,
        microsoft_tenant_id=microsoft_tenant_id,
    )
