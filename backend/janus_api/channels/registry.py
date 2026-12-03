"""Provider registry — returns the right adapter for a channel connection."""

from __future__ import annotations

from janus_api.channels.meta_cloud import MetaCloudProvider
from janus_api.channels.sandbox import SandboxProvider
from janus_api.channels.ses_provider import SESProvider
from janus_api.channels.smtp_provider import SMTPProvider

_meta_cloud = MetaCloudProvider()
_sandbox = SandboxProvider()
_smtp = SMTPProvider()
_ses = SESProvider()

PROVIDERS = {
    "meta_cloud": _meta_cloud,
    "sandbox": _sandbox,
    "smtp": _smtp,
    "ses": _ses,
}


def get_provider(
    provider_key: str,
) -> MetaCloudProvider | SandboxProvider | SMTPProvider | SESProvider:
    p = PROVIDERS.get(provider_key)
    if p is None:
        raise ValueError(f"Unknown channel provider: {provider_key}")
    return p
