"""What is still missing before each integration can be connected, in one command.

    uv run python -m janus_api.plugins.setup              check everything
    uv run python -m janus_api.plugins.setup --register   also set the Facebook Page webhook

For whoever runs the server, after putting the platform keys in its environment. It says which
settings are there and which are missing (names only, never a value), prints every address to
paste into Meta, Google, Microsoft and the rest, and asks Meta whether the app id and secret
work and which webhooks are on.

`--register` sets the app's Page webhook (leads, Messenger) through Meta's API. Instagram's and
WhatsApp's can only be set in the App Dashboard:
https://developers.facebook.com/docs/graph-api/reference/application/subscriptions/
"""

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from pydantic import SecretStr

import janus_api.main  # noqa: F401 - loads the app's modules in the order they expect
from janus_api.calendars.providers import redirect_uri as calendar_uri
from janus_api.core.config import Settings, get_settings
from janus_api.core.errors import ApiError
from janus_api.imports.providers import hubspot, zoho
from janus_api.plugins.meta_service import CHAT_FIELDS, LEAD_FIELDS, PERMISSIONS
from janus_api.plugins.providers import google_sheets, mail_oauth, meta_graph, typeform

# The fields Janus acts on, per webhook object of the Meta app.
WEBHOOK_FIELDS = {
    "page": sorted({*LEAD_FIELDS, *CHAT_FIELDS}),
    "instagram": ["messages", "messaging_postbacks"],
    "whatsapp_business_account": [
        "account_update",
        "history",
        "message_template_quality_update",
        "message_template_status_update",
        "messages",
        "smb_app_state_sync",
        "smb_message_echoes",
        "template_category_update",
    ],
}
WHERE = {
    "page": "Page (lead forms, Messenger)",
    "instagram": "Instagram (direct messages)",
    "whatsapp_business_account": "WhatsApp Business Account",
}


@dataclass
class Item:
    """One integration: the settings it needs, and the addresses to paste at the provider."""

    name: str
    settings: tuple[str, ...]
    paste: tuple[tuple[str, str], ...] = ()
    then: str = ""
    missing: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return not self.missing


def env_name(setting: str) -> str:
    return f"JANUS_{setting.upper()}"


def _present(settings: Settings, name: str) -> bool:
    value = getattr(settings, name)
    return bool(value.get_secret_value() if isinstance(value, SecretStr) else value)


def items(settings: Settings) -> list[Item]:
    web = settings.frontend_url.rstrip("/")
    api = str(settings.public_api_url).rstrip("/")
    meta = ("meta_app_id", "meta_app_secret", "meta_webhook_verify_token")
    google = ("google_client_id", "google_client_secret")
    microsoft = ("microsoft_client_id", "microsoft_client_secret")
    login = ("Valid OAuth redirect URI", meta_graph.redirect_uri())
    listed = [
        Item(
            "Facebook and Instagram lead forms",
            (*meta, "meta_login_config_id"),
            (
                login,
                ("Webhook callback URL (Page, Instagram, WhatsApp)", f"{api}/v1/ingest/meta"),
                ("Deauthorize callback URL", f"{api}/v1/ingest/meta/deauthorize"),
                ("Data deletion callback URL", f"{api}/v1/ingest/meta/data-deletion"),
            ),
            "The login configuration must ask for: " + ", ".join(PERMISSIONS["leads"]) + ".",
        ),
        Item(
            "Facebook Messenger and Instagram Direct",
            (*meta, "meta_messaging_config_id"),
            (login,),
            "The login configuration must ask for: "
            + ", ".join(sorted({*PERMISSIONS["messenger"], *PERMISSIONS["instagram"]}))
            + ".",
        ),
        Item(
            "WhatsApp Business (Connect with Facebook)",
            (*meta, "meta_es_config_id"),
            (("Allowed domain for the JavaScript SDK", web),),
            "The Embedded Signup configuration must ask for: whatsapp_business_management, "
            "whatsapp_business_messaging.",
        ),
        Item(
            "Google Sheets and Google Forms",
            (*google, "google_picker_api_key", "google_app_id"),
            (("Authorized redirect URI", google_sheets.redirect_uri()),),
        ),
        Item(
            "Gmail inboxes",
            (*google, "gmail_approved"),
            (("Authorized redirect URI", mail_oauth.redirect_uri("gmail")),),
            "Set JANUS_GMAIL_APPROVED=true only once Google has approved Janus.",
        ),
        Item(
            "Google Calendar",
            (*google, "google_calendar_approved"),
            (("Authorized redirect URI", calendar_uri("google")),),
            "Set JANUS_GOOGLE_CALENDAR_APPROVED=true only once Google has approved Janus.",
        ),
        Item(
            "Microsoft 365 inboxes and Outlook Calendar",
            microsoft,
            (
                ("Redirect URI (inboxes)", mail_oauth.redirect_uri("microsoft")),
                ("Redirect URI (calendar)", calendar_uri("microsoft")),
            ),
        ),
        Item(
            "Typeform",
            ("typeform_client_id", "typeform_client_secret"),
            (("Redirect URI", typeform.redirect_uri()),),
        ),
        Item(
            "Moving in from Zoho CRM",
            ("zoho_client_id", "zoho_client_secret"),
            (("Authorized redirect URI", zoho.redirect_uri()),),
        ),
        Item(
            "Moving in from HubSpot",
            ("hubspot_client_id", "hubspot_client_secret"),
            (("Redirect URL", hubspot.redirect_uri()),),
        ),
    ]
    for item in listed:
        item.missing = [env_name(s) for s in item.settings if not _present(settings, s)]
        if settings.meta_login_config_id:
            # One login configuration that asks for every permission does for both.
            messaging = env_name("meta_messaging_config_id")
            item.missing = [name for name in item.missing if name != messaging]
    return listed


# Connected with the company's own keys, inside Janus: this server needs nothing for them.
NO_SETUP = (
    "IndiaMART, JustDial, TradeIndia and portal emails",
    "WhatsApp through 360dialog, Gupshup, WATI, DoubleTick, AiSensy or Interakt",
    "Google Ads lead forms",
    "Shopify and WooCommerce",
    "Razorpay and Cashfree payments on invoices",
    "Slack and Microsoft Teams alerts",
    "Exotel, MyOperator, Tata Smartflo, Knowlarity and Ozonetel",
    "Zapier, Make, Pabbly Connect, webhooks and the REST API",
    "IMAP inboxes, website forms and spreadsheet imports",
)


def public(url: str) -> bool:
    """Whether Meta could reach this address at all: https, and not this computer."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and "." in host and not host.endswith((".local", ".localhost"))


async def register_page_webhook() -> None:
    settings = get_settings()
    callback = f"{str(settings.public_api_url).rstrip('/')}/v1/ingest/meta"
    if not public(callback):
        raise ApiError(
            "not_public",
            "JANUS_PUBLIC_API_URL must be a public https address: Meta calls it to check it.",
            422,
        )
    if not settings.meta_verify_token:
        raise ApiError(
            "meta_not_configured", "JANUS_META_WEBHOOK_VERIFY_TOKEN is not set yet.", 422
        )
    await meta_graph.call(
        "POST",
        f"{settings.meta_app_id}/subscriptions",
        meta_graph.app_token(),
        data={
            "object": "page",
            "callback_url": callback,
            "verify_token": settings.meta_verify_token,
            "fields": ",".join(WEBHOOK_FIELDS["page"]),
            "include_values": True,
        },
    )


def _field_names(row: dict[str, object]) -> set[str]:
    listed = row.get("fields")
    return {
        str(f.get("name") if isinstance(f, dict) else f)
        for f in (listed if isinstance(listed, list) else [])
    }


async def meta_webhooks() -> list[tuple[str, str]]:
    """Per webhook object, what is wrong with it ("" when it is right), as Meta reports it.
    Raises MetaError when the app id or secret is wrong."""
    settings = get_settings()
    callback = f"{str(settings.public_api_url).rstrip('/')}/v1/ingest/meta"
    body = await meta_graph.call(
        "GET", f"{settings.meta_app_id}/subscriptions", meta_graph.app_token()
    )
    data = body.get("data")
    found = {
        str(row.get("object")): row
        for row in (data if isinstance(data, list) else [])
        if isinstance(row, dict)
    }
    out = []
    for name, wanted in WEBHOOK_FIELDS.items():
        row = found.get(name)
        if row is None or row.get("active") is False:
            problem = "not set up"
        elif row.get("callback_url") != callback:
            problem = f"sends to another address ({row.get('callback_url')})"
        else:
            gone = sorted(set(wanted) - _field_names(row))
            problem = "not subscribed to " + ", ".join(gone) if gone else ""
        out.append((name, problem))
    return out


async def run(register: bool) -> int:
    settings = get_settings()
    broken = False
    print("Janus integrations: what this server still needs\n")
    for item in items(settings):
        print(f"[{'ready' if item.ready else 'missing'}] {item.name}")
        if item.missing:
            print(f"    set: {', '.join(item.missing)}")
        for label, value in item.paste:
            print(f"    {label}: {value}")
        if item.then:
            print(f"    {item.then}")
    print("\nReady without any setup here (each company pastes its own keys in Plugins):")
    for name in NO_SETUP:
        print(f"    {name}")
    for name in ("frontend_url", "public_api_url"):
        value = str(getattr(settings, name))
        if not public(value):
            print(
                f"\n{env_name(name)} is {value}: Meta, Google and the others need a public "
                "https address."
            )
    print("\nMeta app")
    if not meta_graph.configured():
        print("    Not checked: set JANUS_META_APP_ID and JANUS_META_APP_SECRET first.")
        return 1 if register else 0
    if register:
        try:
            await register_page_webhook()
            print("    The Page webhook is set.")
        except ApiError as error:
            print(f"    The Page webhook could not be set: {error.message}")
            broken = True
    try:
        for name, problem in await meta_webhooks():
            print(f"    {WHERE[name]} webhook: {problem or 'on'}")
            if problem:
                broken = True
                if name == "page":
                    print("        run this command again with --register")
                else:
                    print(
                        "        set it in the App Dashboard → Webhooks: the callback URL above, "
                        "the verify token from JANUS_META_WEBHOOK_VERIFY_TOKEN, fields "
                        + ", ".join(WEBHOOK_FIELDS[name])
                    )
    except ApiError as error:
        print(f"    Meta did not accept the app id and secret: {error.message}")
        broken = True
    return 1 if broken else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check what each Janus integration still needs.")
    parser.add_argument(
        "--register", action="store_true", help="set the Facebook Page webhook on the Meta app"
    )
    sys.exit(asyncio.run(run(parser.parse_args().register)))
