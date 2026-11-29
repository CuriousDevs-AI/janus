"""The provider for each WhatsApp number (see base.py for the contract)."""

from janus_api.core.errors import ApiError
from janus_api.core.security import cipher

# Mailboxes read by IMAP, Microsoft 365 or Gmail (plugin "email_inbox"); they send like SMTP.
from janus_api.plugins.providers.mail_send import EmailAccount
from janus_api.whatsapp.models import WhatsAppConnection
from janus_api.whatsapp.providers.base import Account, Health, Provider, Sent, Upload
from janus_api.whatsapp.providers.bsp import AiSensy, Dialog360, DoubleTick, Gupshup, Interakt, Wati
from janus_api.whatsapp.providers.cloud import CloudApi

_REGISTRY: dict[str, Provider] = {
    "meta": CloudApi("meta"),
    "meta_es": CloudApi("meta_es"),
    "360dialog": Dialog360(),
    "gupshup": Gupshup(),
    "wati": Wati(),
    "doubletick": DoubleTick(),
    "aisensy": AiSensy(),
    "interakt": Interakt(),
    # One email provider; provider_config["email_provider"] says how the inbox is connected:
    # forwarding | imap_smtp (both send by SMTP) | microsoft | gmail.
    "email": EmailAccount(),
}

LABELS = {
    "meta": "Meta Cloud API (your own app)",
    "meta_es": "Meta (connected with Facebook)",
    "360dialog": "360dialog",
    "gupshup": "Gupshup",
    "wati": "WATI",
    "doubletick": "DoubleTick",
    "aisensy": "AiSensy",
    "interakt": "Interakt",
    "email": "Email (your mail server)",
    "messenger": "Facebook Messenger (connected with Facebook)",
    "instagram": "Instagram Direct (connected with Facebook)",
}


def _meta_chat(name: str) -> None:
    # Messenger and Instagram Direct speak the same send contract (plugins/providers/meta_chat),
    # registered on first use so the two packages can import each other's shapes.
    if name in ("messenger", "instagram") and name not in _REGISTRY:
        from janus_api.plugins.providers.meta_chat import MetaChat

        _REGISTRY[name] = MetaChat(name)


# Providers whose API lives on a per-customer host: only their own domains are allowed, so a key
# can never be sent somewhere else.
HOSTS = {"wati": (".wati.io",)}


def check_host(provider: str, value: str) -> str:
    from urllib.parse import urlsplit

    allowed = HOSTS.get(provider)
    parts = urlsplit(value.strip() if "://" in value else f"https://{value.strip()}")
    host = (parts.hostname or "").lower()
    if not allowed or parts.scheme != "https" or not host.endswith(allowed):
        raise ApiError(
            "api_host_invalid", "Use the API address from your provider's dashboard.", 422
        )
    path = parts.path.rstrip("/")
    return f"https://{host}{path}"


def register(name: str, provider: Provider) -> None:
    _REGISTRY[name] = provider


def get(name: str) -> Provider:
    _meta_chat(name)
    provider = _REGISTRY.get(name)
    if provider is None:
        raise ApiError("provider_unavailable", "This WhatsApp provider is not available.", 503)
    return provider


def capabilities(name: str) -> frozenset[str]:
    _meta_chat(name)
    provider = _REGISTRY.get(name)
    return provider.capabilities if provider else frozenset()


def _decrypt(value: str) -> str:
    from cryptography.fernet import InvalidToken

    try:
        return cipher().decrypt(value.encode()).decode()
    except InvalidToken as error:
        raise ApiError(
            "encryption_unavailable", "WhatsApp credentials could not be decrypted.", 503
        ) from error


def account_for(row: WhatsAppConnection) -> Account:
    from janus_api.core.config import get_settings

    # Numbers connected through Embedded Signup are signed with our own Meta app's secret.
    webhook_secret = (
        get_settings().meta_secret
        if row.provider in ("meta_es", "messenger", "instagram")
        else _decrypt(row.app_secret_encrypted)
    )
    return Account(
        provider=row.provider,
        phone_id=row.phone_number_id,
        waba_id=row.waba_id,
        secret=_decrypt(row.access_token_encrypted),
        webhook_secret=webhook_secret,
        config=dict(row.provider_config or {}),
    )


__all__ = [
    "HOSTS",
    "LABELS",
    "check_host",
    "Account",
    "Health",
    "Provider",
    "Sent",
    "Upload",
    "account_for",
    "capabilities",
    "get",
    "register",
]
