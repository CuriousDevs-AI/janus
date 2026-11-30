import base64
import ipaddress
import re
from decimal import Decimal
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="JANUS_", extra="ignore")
    database_url: str
    migration_database_url: str = ""
    # Lets an operator call POST /health/migrate and see GET /health/db in full, sent as the
    # X-Janus-Deploy-Token header. Unset (the default): those endpoints answer 404 / only "ok".
    migrate_token: SecretStr = SecretStr("")
    jwt_secret: SecretStr = Field(min_length=32)
    encryption_key: SecretStr = SecretStr("")
    # Several Fernet keys, comma separated, newest first: the first encrypts, all decrypt.
    encryption_keys: SecretStr = SecretStr("")
    environment: Literal["development", "production", "test"] = "development"
    email_backend: Literal["console", "smtp"] = "console"
    email_from: str = "Janus by CuriousDevs <hello@localhost>"
    smtp_host: str = "localhost"
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_starttls: bool = True
    smtp_ssl: bool = False
    s3_endpoint_url: str | None = None
    s3_region: str = "ap-south-1"
    s3_bucket: str = ""
    s3_access_key_id: SecretStr = SecretStr("")
    s3_secret_access_key: SecretStr = SecretStr("")
    s3_public_base_url: str = ""
    public_api_url: HttpUrl = HttpUrl("http://localhost:8000")
    ai_allowed_base_urls: list[HttpUrl] = Field(default_factory=list)
    # Portfolio questions to a language model: a monthly spend cap per company key, in US dollars,
    # and a daily number of questions per person.
    portfolio_ai_monthly_usd: Decimal = Decimal("5")
    # The account's plan limits companies and seats. Off only for tests that are not about plans.
    plan_limits: bool = True
    # Razorpay, for paying for a plan. Left empty, payments are not connected.
    razorpay_key_id: str = ""
    razorpay_key_secret: SecretStr = SecretStr("")
    razorpay_webhook_secret: SecretStr = SecretStr("")
    portfolio_ai_daily_questions: int = 100
    # Janus as the seller on its own tax invoices. Set before taking payments in production.
    janus_legal_name: str = "Janus"
    janus_gstin: str = ""
    janus_state_code: str = ""
    janus_address: str = ""
    # Meta (one Janus app for WhatsApp Embedded Signup, Lead Ads, Messenger and Instagram).
    # The Graph API version is pinned here, in one place: Meta keeps each version about two years
    # (https://developers.facebook.com/docs/graph-api/changelog); v27.0 is the latest (Nov 2026).
    meta_graph_version: str = Field(default="v27.0", pattern=r"^(?:v[0-9]{1,3}\.0)?$")
    meta_app_id: str = ""
    meta_app_secret: SecretStr = SecretStr("")
    # Facebook Login for Business configurations (App Dashboard → Facebook Login for Business →
    # Configurations): Embedded Signup for WhatsApp, one for Lead Ads, one for Messenger and
    # Instagram DMs (falls back to the Lead Ads one when it asks for every permission).
    meta_es_config_id: str = ""
    meta_login_config_id: str = ""
    meta_messaging_config_id: str = ""
    # The verify token typed into the Meta app's webhook settings (app-level callback).
    meta_webhook_verify_token: SecretStr = SecretStr("")
    # Set once Meta approves the Human Agent feature: replies to Messenger and Instagram chats up
    # to 7 days after the customer's last message (otherwise 24 hours).
    meta_human_agent: bool = False
    # Google sign-in, shared by the Google plugins (Sheets, Forms and Gmail): an OAuth web client
    # in a Google Cloud project with the Sheets API and the Picker API on, a browser API key for
    # the Picker (restricted to the Janus origin), and the project number (the Picker's app id).
    # The client id is public (it rides in the sign-in URL); the secret is not. Empty: "waiting
    # for setup". Both redirect URIs (Plugins connect and email sign-in) go on the same client.
    # Company single sign-on (sso/oidc.py, "Sign in with Google Workspace") uses this client too:
    # add {frontend_url}/sso/callback as a redirect URI (Microsoft Entra likewise, below).
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    google_picker_api_key: str = ""
    google_app_id: str = Field(default="", pattern=r"^[0-9]{0,20}$")
    # Gmail also needs Google's restricted-scope verification and the yearly CASA assessment:
    # gmail_approved stays off until both are done.
    gmail_approved: bool = False
    # Google Calendar sync (My account → Calendar) uses the sensitive calendar.events.owned scope:
    # it shows "waiting for Google approval" until Google has verified the app and this is on.
    # Redirect URI to register: {frontend_url}/account/calendar/oauth/google (and .../microsoft).
    google_calendar_approved: bool = False
    # Typeform plugin: an app registered in Typeform's developer area.
    typeform_client_id: SecretStr = SecretStr("")
    typeform_client_secret: SecretStr = SecretStr("")
    # Microsoft 365 / Outlook mail sign-in (Microsoft identity platform, multi-tenant app with
    # delegated Mail.Read, Mail.Send, offline_access). Empty: the sign-in shows as waiting for
    # approval. Other organisations' users can consent only once the app is publisher verified.
    microsoft_client_id: str = ""
    microsoft_client_secret: SecretStr = SecretStr("")
    microsoft_tenant: str = Field(default="common", pattern=r"^[A-Za-z0-9.-]{1,100}$")
    # Bring your data: Janus's own OAuth apps for moving a company's CRM in. Empty: "Sign in with
    # Zoho / HubSpot" shows as waiting for approval; importing their export files still works.
    zoho_client_id: str = ""
    zoho_client_secret: SecretStr = SecretStr("")
    hubspot_client_id: str = ""
    hubspot_client_secret: SecretStr = SecretStr("")
    # The web app (or a load balancer) that forwards browsers' requests, as addresses or CIDR
    # ranges, JSON in the environment: JANUS_TRUSTED_PROXIES='["10.0.0.0/8"]'. Only a request
    # whose direct peer is in this list may name the browser's address, in X-Janus-Client-IP (set
    # by app/api/backend from JANUS_CLIENT_IP_FROM). Empty (the default): every request's address
    # is its direct peer, and nothing a client sends can change it.
    trusted_proxies: list[str] = Field(default_factory=list)
    form_limit_per_minute: int = Field(default=10, ge=1, le=120)
    # Requests one public API key may make each minute (developers/keys.py).
    developer_api_per_minute: int = Field(default=120, ge=1, le=6000)
    frontend_url: str = "http://localhost:3000"
    # Voice calls: STUN and TURN servers, comma-separated. TURN credentials are minted per person
    # from the shared secret (coturn's use-auth-secret), so no TURN password reaches the browser.
    stun_urls: str = ""
    turn_urls: str = ""
    turn_secret: SecretStr = SecretStr("")
    turn_ttl_seconds: int = Field(default=3600, ge=300, le=86400)
    ice_transport_policy: Literal["all", "relay"] = "all"
    # Web Push (VAPID): the raw P-256 private key, base64url, and a contact for push services.
    # Empty turns push off; announcements still go by email and in-app alerts.
    vapid_private_key: SecretStr = SecretStr("")
    vapid_subject: str = "mailto:support@janus.local"

    @field_validator("meta_graph_version", mode="before")
    @classmethod
    def meta_graph_default(cls, value: object) -> object:
        """An empty JANUS_META_GRAPH_VERSION (as older .env files have) means the pinned default,
        not "no version"."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return cls.model_fields["meta_graph_version"].default
        return value

    @field_validator("trusted_proxies")
    @classmethod
    def proxy_ranges(cls, value: list[str]) -> list[str]:
        for entry in value:
            try:
                ipaddress.ip_network(entry.strip(), strict=False)
            except ValueError as error:
                raise ValueError(f"JANUS_TRUSTED_PROXIES: {entry!r} is not an address") from error
        return [entry.strip() for entry in value]

    @property
    def meta_secret(self) -> str:
        """The Meta app secret as text ("" when this deployment has none)."""
        value = self.meta_app_secret
        return value.get_secret_value() if isinstance(value, SecretStr) else str(value or "")

    @property
    def meta_verify_token(self) -> str:
        value = self.meta_webhook_verify_token
        return value.get_secret_value() if isinstance(value, SecretStr) else str(value or "")

    @property
    def stun_list(self) -> list[str]:
        return [url.strip() for url in self.stun_urls.split(",") if url.strip()]

    @property
    def turn_list(self) -> list[str]:
        return [url.strip() for url in self.turn_urls.split(",") if url.strip()]

    @model_validator(mode="after")
    def ice_settings(self) -> Self:
        if any(not url.startswith(("stun:", "stuns:")) for url in self.stun_list):
            raise ValueError("Each JANUS_STUN_URLS entry must start with stun: or stuns:")
        if any(not url.startswith(("turn:", "turns:")) for url in self.turn_list):
            raise ValueError("Each JANUS_TURN_URLS entry must start with turn: or turns:")
        if self.turn_list and len(self.turn_secret.get_secret_value()) < 32:
            raise ValueError("TURN servers need a JANUS_TURN_SECRET of at least 32 characters")
        return self

    @model_validator(mode="after")
    def push_settings(self) -> Self:
        key = self.vapid_private_key.get_secret_value()
        if key:
            try:
                raw = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
            except ValueError as error:
                raise ValueError("JANUS_VAPID_PRIVATE_KEY must be base64url") from error
            if len(raw) != 32:
                raise ValueError("JANUS_VAPID_PRIVATE_KEY must be a 32-byte P-256 key")
        if not self.vapid_subject.startswith(("mailto:", "https://")):
            raise ValueError("JANUS_VAPID_SUBJECT must be a mailto: or https:// contact")
        return self

    @model_validator(mode="after")
    def production_settings(self) -> Self:
        url = self.public_api_url
        if url.username or url.password or url.query or url.fragment or url.path not in (None, "/"):
            raise ValueError("Public API URL must be an origin without credentials or a path")
        if self.environment == "production":
            if self.email_backend != "smtp":
                raise ValueError("Production requires SMTP email delivery")
            if self.public_api_url.scheme != "https":
                raise ValueError("Production API URL must use HTTPS")
            if not self.frontend_url.startswith("https://"):
                raise ValueError("Production frontend URL must use HTTPS")
            # Seller details on invoices: GSTIN is optional (unregistered sellers don't charge GST),
            # but the legal name and address are always needed so invoices say who billed.
            if self.razorpay_key_id:
                if self.janus_gstin:
                    gstin = self.janus_gstin.strip().upper()
                    if not re.fullmatch(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]", gstin):
                        raise ValueError("JANUS_GSTIN must be a valid GSTIN if provided")
                    if self.janus_state_code != gstin[:2]:
                        raise ValueError("JANUS_STATE_CODE must be the GSTIN's first two digits")
                if self.janus_legal_name.strip() in ("", "Janus") or not self.janus_address.strip():
                    raise ValueError(
                        "Taking payments in production needs JANUS_LEGAL_NAME and JANUS_ADDRESS"
                    )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
