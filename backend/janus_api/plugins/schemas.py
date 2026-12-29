from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator

from janus_api.sources.schemas import FieldMapping

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Health = Literal["connected", "needs_attention", "disconnected"]
OwnerRule = Literal["crm_rule", "fixed", "round_robin", "by_field"]
RepeatMode = Literal["open_lead", "new_lead"]
StartStage = Literal["new", "contacted", "qualified"]


class MethodOut(BaseModel):
    method: str
    available: bool
    reason: str | None = None


class FieldOut(BaseModel):
    key: str
    label: str
    kind: str
    required: bool
    help: str
    placeholder: str


class PluginOut(BaseModel):
    key: str
    name: str
    category: str
    summary: str
    plugAndPlay: str
    india: bool
    # available | needs_approval | coming_next | later
    availability: str
    availabilityNote: str
    methods: list[MethodOut]
    workspaces: list[str]
    singleRoute: bool
    repeatDefault: RepeatMode
    fields: list[FieldOut]
    steps: list[str]
    note: str
    docsUrl: str | None
    # Connected on this other page of Janus (a person's own calendar); "" when it is here.
    page: str = ""
    connections: int = 0


class CategoryOut(BaseModel):
    name: str
    plugins: list[PluginOut]


class EndpointOut(BaseModel):
    """The inbound address Janus keeps for the account. Never carries the secret itself."""

    sourceId: str
    kind: str
    preset: str
    ingestUrl: str | None
    # header (X-Janus-Token), url_token (in the URL, for providers that cannot send headers),
    # hmac (signed custom webhooks), signed (by the
    # provider, with a key both sides hold), google_key, api_key (Bearer), origin (website), upload
    auth: str
    headerName: str | None = None
    allowedOrigins: list[str] = []
    # The provider makes the signing key: it is pasted into Janus, and whether that was done.
    keyFromProvider: bool = False
    keySaved: bool = True


class RouteBrief(BaseModel):
    id: str
    crmId: str | None
    crmName: str
    enabled: bool


class ConnectionOut(BaseModel):
    id: str
    plugin: str
    pluginName: str
    category: str
    label: str
    status: Literal["connected", "needs_attention", "disconnected"]
    health: Health
    healthReason: str
    lastEventAt: datetime | None
    lastError: str | None
    lastErrorAt: datetime | None
    tokenExpiresAt: datetime | None
    createdAt: datetime
    endpoint: EndpointOut | None
    numberId: str | None = None
    singleRoute: bool
    routes: list[RouteBrief]
    received7d: int = 0
    failed7d: int = 0
    leads: int = 0


class ConnectionSecretOut(ConnectionOut):
    """Shown once, right after connecting or a token change."""

    secret: str | None = None
    secretKind: Literal["token", "signing_secret", "api_key"] | None = None
    callbackUrl: str | None = None


class ConnectInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plugin: str = Field(min_length=2, max_length=40)
    label: Label
    origins: list[str] = Field(default_factory=list, max_length=20)
    # The CRM to switch it on for right away (the owner usually connects for one CRM first).
    crmId: int | None = None


class SigningKeyInput(BaseModel):
    """The key a provider signs its webhooks with, pasted from its own page."""

    model_config = ConfigDict(extra="forbid")
    key: SecretStr = Field(min_length=16, max_length=300)


AlertEvent = Literal[
    "lead.created",
    "lead.updated",
    "lead.stage_changed",
    "deal.stage_changed",
    "deal.won",
    "deal.lost",
    "customer.created",
    "quote.accepted",
    "task.completed",
]


class AlertConnectInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plugin: Literal["slack", "microsoft_teams"]
    label: Label
    url: SecretStr = Field(min_length=8, max_length=2000)
    events: list[AlertEvent] = Field(min_length=1, max_length=9)


class AlertChangeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    events: list[AlertEvent] = Field(min_length=1, max_length=9)


class AlertChoice(BaseModel):
    id: str
    label: str


class AlertSettingsOut(BaseModel):
    events: list[str]
    choices: list[AlertChoice]


class RenameInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: Label


class TestInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sendTestLead: bool = False


class TestCheck(BaseModel):
    name: str
    ok: bool
    detail: str


class TestOut(BaseModel):
    ok: bool
    checks: list[TestCheck]
    testEventId: str | None = None


class SyncEventOut(BaseModel):
    id: str
    receivedAt: datetime
    status: Literal["pending", "processed", "failed"]
    result: str | None
    # In words: "New lead", "Added to Asha's open lead", "Phone number is not valid" …
    summary: str
    reason: str | None
    leadId: str | None
    customerId: str | None
    crmId: str | None
    crmName: str | None
    retryable: bool


class OwnerRuleItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    userId: int


class OwnerRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # fixed: who gets every lead; otherwise who gets a lead nobody else takes.
    userId: int | None = None
    # round_robin: the people in turn (empty: the CRM's own round-robin).
    members: list[int] = Field(default_factory=list, max_length=100)
    # by_field: which field decides ("city", "campaign" or a field of the provider's payload).
    field: str | None = Field(default=None, max_length=200, pattern=r"^[A-Za-z0-9_.-]+$")
    rules: list[OwnerRuleItem] = Field(default_factory=list, max_length=100)


class FilterRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_.-]+$")
    values: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    ] = Field(min_length=1, max_length=50)


class RouteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    stage: StartStage | None = None
    ownerRule: OwnerRule = "crm_rule"
    ownerRules: OwnerRules = Field(default_factory=OwnerRules)
    sourceLabel: str = Field(default="", max_length=120)
    fieldMapping: list[FieldMapping] | None = Field(default=None, min_length=1, max_length=8)
    filter: list[FilterRule] = Field(default_factory=list, max_length=10)
    repeatMode: RepeatMode | None = None

    @model_validator(mode="after")
    def rule_complete(self) -> Self:
        rules = self.ownerRules
        if self.ownerRule == "fixed" and rules.userId is None:
            raise ValueError("Choose who gets every lead")
        if self.ownerRule == "round_robin" and not rules.members:
            raise ValueError("Choose the people who take turns")
        if self.ownerRule == "by_field" and (not rules.field or not rules.rules):
            raise ValueError("Choose the field and who gets which value")
        if self.fieldMapping and len({m.mapsTo for m in self.fieldMapping}) != len(
            self.fieldMapping
        ):
            raise ValueError("Map each contact field only once")
        return self


class RouteCreate(RouteInput):
    connectionId: int
    workspace: Literal["crm_sales"] = "crm_sales"
    crmId: int | None = None


class RouteUpdate(BaseModel):
    """Every field optional: a switch on the board sends only enabled."""

    model_config = ConfigDict(extra="forbid")
    crmId: int | None = None
    enabled: bool | None = None
    stage: StartStage | None = None
    ownerRule: OwnerRule | None = None
    ownerRules: OwnerRules | None = None
    sourceLabel: str | None = Field(default=None, max_length=120)
    fieldMapping: list[FieldMapping] | None = Field(default=None, min_length=1, max_length=8)
    filter: list[FilterRule] | None = Field(default=None, max_length=10)
    repeatMode: RepeatMode | None = None
    # Lets a client clear the stage or mapping back to the defaults.
    clear: list[Literal["stage", "fieldMapping"]] = Field(default_factory=list)


class RouteOut(BaseModel):
    id: str
    connectionId: str
    plugin: str
    pluginName: str
    connectionLabel: str
    connectionHealth: Health
    workspace: str
    crmId: str | None
    crmName: str
    enabled: bool
    stage: str | None
    ownerRule: OwnerRule
    ownerRules: OwnerRules
    sourceLabel: str
    fieldMapping: list[FieldMapping] | None
    endpointMapping: list[FieldMapping]
    filter: list[FilterRule]
    repeatMode: RepeatMode
    singleRoute: bool
    leads: int = 0
    lastEventAt: datetime | None = None


class RouteSummaryOut(BaseModel):
    """What a source switched on in a CRM does, for anyone in CRM & Sales: no secrets, no
    mapping or filters, owners by name."""

    id: str
    connectionId: str
    plugin: str
    pluginName: str
    category: str
    connectionLabel: str
    connectionHealth: Health
    healthReason: str
    crmId: str | None
    crmName: str
    stage: str | None
    ownerRule: OwnerRule
    # fixed: the person; round_robin: the people in turn; by_field: who is set per value.
    ownerNames: list[str]
    ownerField: str | None
    # Who gets a lead nobody else takes (crm_rule / by_field).
    fallbackName: str | None
    singleRoute: bool
    leads: int = 0
    received7d: int = 0
    lastEventAt: datetime | None = None
