"""Marketplace accounts: connect input and what the Plugins panel shows for each account."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from janus_api.plugins.schemas import ConnectionSecretOut


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # IndiaMART Pull API v2 key (glusr_crm_key).
    crmKey: str | None = Field(default=None, max_length=200)
    # TradeIndia My Inquiry API.
    userId: str | None = Field(default=None, max_length=40)
    profileId: str | None = Field(default=None, max_length=40)
    key: str | None = Field(default=None, max_length=200)


class ConnectInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plugin: str = Field(min_length=2, max_length=40)
    label: str = Field(default="", max_length=120)
    crmId: int | None = None
    credentials: Credentials | None = None
    # How far back the first pull goes (IndiaMART up to 365 days, TradeIndia up to 90).
    backfillDays: int = Field(default=7, ge=1, le=365)


class CredentialsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    credentials: Credentials
    backfillDays: int | None = Field(default=None, ge=1, le=365)


class FetchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    backfillDays: int | None = Field(default=None, ge=1, le=365)


class GuidedEmail(BaseModel):
    subject: str
    body: str


class MarketplaceOut(BaseModel):
    connectionId: str
    plugin: str
    # Ways in this account has.
    push: bool
    email: bool
    pull: bool
    guided: bool
    # The full private URL, only right after connecting or making a new one.
    intakeUrl: str | None = None
    # The URL without its token, to recognise it.
    intakeHint: str | None = None
    guidedEmail: GuidedEmail | None = None
    keyHint: str | None = None
    pollEnabled: bool
    lastCallAt: datetime | None
    lastOkAt: datetime | None
    nextAt: datetime | None
    blockedUntil: datetime | None
    problem: str | None
    backfillFrom: datetime | None
    reachedAt: datetime | None
    backfillPercent: int | None
    # IndiaMART expires a key unused for 7 days.
    keyAliveUntil: datetime | None
    pulled: int
    pullOnly: int
    pushed: int
    pushedAt: datetime | None
    emails: int
    emailedAt: datetime | None
    unmapped: int
    maxBackfillDays: int | None
    warnings: list[str]


class ConnectedOut(ConnectionSecretOut):
    marketplace: MarketplaceOut
