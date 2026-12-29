"""What a plugin is: the shape every catalogue entry fills in.

A new plugin is one entry in one family module (marketplaces.py, ads.py …); a new family is a new
module plus one line in janus_api/plugins/registry.py. Nothing here talks to the database.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from janus_api.core.config import Settings

Category = Literal[
    "Marketplaces",
    "Ads",
    "Messaging",
    "Email",
    "Forms & sheets",
    "Telephony",
    "Automation tools",
    "Bring your data",
    "Finance",
    "Productivity",
    "Commerce",
]

CATEGORIES: tuple[Category, ...] = (
    "Marketplaces",
    "Ads",
    "Messaging",
    "Email",
    "Forms & sheets",
    "Telephony",
    "Automation tools",
    "Bring your data",
    "Finance",
    "Productivity",
    "Commerce",
)

# How an admin connects it:
#   webhook_url   Janus gives a URL (and a token) to paste into the provider
#   api_key       the admin pastes keys from the provider
#   oauth         sign in with the provider and pick what to connect
#   guided_email  the provider's staff set it up; Janus writes the email to send them
#   upload        a file (CSV / Excel export)
#   embed         a form snippet for the company's website
#   number        a WhatsApp number or inbox, set up in its own steps
Method = Literal["webhook_url", "api_key", "oauth", "guided_email", "upload", "embed", "number"]

# built: works on Janus today. next: being built now (Phase 1-3 of the plugins plan).
# later: for a workspace that is not using plugins yet (Finance, everyone's calendar, commerce).
Stage = Literal["built", "next", "later"]

Workspace = Literal["crm_sales"]


@dataclass(frozen=True)
class FormField:
    key: str
    label: str
    kind: Literal["text", "secret", "origins", "email"] = "text"
    required: bool = True
    help: str = ""
    placeholder: str = ""


@dataclass(frozen=True)
class Requirement:
    """Something this deployment needs before a connect method works (platform app credentials).
    `missing` answers None when it is there, else what to tell the admin, honestly."""

    method: Method
    missing: Callable[[Settings], str | None]


@dataclass(frozen=True)
class Plugin:
    key: str
    name: str
    category: Category
    summary: str
    # What the admin actually does, in three words: "Paste once", "Click and pick".
    plug_and_play: str
    methods: tuple[Method, ...]
    stage: Stage
    india: bool = False
    # Workspaces that may switch it on. Lead sources are for CRM & Sales today.
    workspaces: tuple[Workspace, ...] = ("crm_sales",)
    # For built lead plugins: the inbound endpoint Janus keeps for it (source_connections.kind)
    # and the provider preset that reads its payload.
    endpoint: Literal["webhook", "embed", "api_key", "csv", "oauth"] | None = None
    preset: str = "custom"
    # A new route's default for a repeat enquiry from someone already in the CRM.
    repeat_default: Literal["open_lead", "new_lead"] = "new_lead"
    # A chat channel files every conversation in exactly one CRM, always on.
    single_route: bool = False
    fields: tuple[FormField, ...] = ()
    steps: tuple[str, ...] = ()
    # Shown beside "Coming next" or under the steps: what is honestly in the way, or a caution.
    note: str = ""
    docs_url: str | None = None
    requirements: tuple[Requirement, ...] = field(default_factory=tuple)
    # False for plugins that bring data in once (an importer) rather than feed a CRM route.
    routable: bool = True
    # Connected on another page of Janus (each person's own calendar): where that is.
    page: str = ""


META_APPROVAL = "Janus is being approved by Meta for this."
META_WAITING = f"{META_APPROVAL} Until then, connect through your provider."


def meta_app(settings: Settings) -> str | None:
    """WhatsApp Embedded Signup: the app, its secret and the Embedded Signup configuration."""
    if (
        settings.meta_app_id
        and settings.meta_secret
        and settings.meta_es_config_id
        and settings.meta_graph_version
    ):
        return None
    return META_WAITING


def meta_leads_app(settings: Settings) -> str | None:
    """Lead Ads: the app, its secret, the webhook verify token and the Lead Ads Facebook Login
    for Business configuration (set only once Meta has approved the permissions)."""
    if (
        settings.meta_app_id
        and settings.meta_secret
        and settings.meta_verify_token
        and settings.meta_login_config_id
        and settings.meta_graph_version
    ):
        return None
    return f"{META_APPROVAL} Until then, send these leads through Zapier or Make."


def meta_messaging_app(settings: Settings) -> str | None:
    if (
        settings.meta_app_id
        and settings.meta_secret
        and settings.meta_verify_token
        and (settings.meta_messaging_config_id or settings.meta_login_config_id)
        and settings.meta_graph_version
    ):
        return None
    return f"{META_APPROVAL} Until then, answer these chats in Meta Business Suite."
