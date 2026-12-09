from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

BrowserKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{32,128}$")]
State = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{32,128}$")]


class SsoStart(BaseModel):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=320)]
    # A random value the browser keeps (sessionStorage) and sends again to finish, so a sign-in
    # started in one browser cannot be finished in another.
    browserKey: BrowserKey


class SsoRedirect(BaseModel):
    redirectUrl: str
    provider: str


class SsoFinish(BaseModel):
    state: State
    browserKey: BrowserKey
    code: str | None = Field(default=None, max_length=4096)


class SamlAcsResult(BaseModel):
    state: str


class DomainOut(BaseModel):
    id: str
    domain: str
    verified: bool
    verifiedAt: datetime | None
    lastCheckedAt: datetime | None
    lastError: str
    # The DNS record to add: a TXT record on the domain itself with this value.
    txtName: str
    txtValue: str


class DomainCreate(BaseModel):
    domain: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=253)]


class CertificateOut(BaseModel):
    expiresAt: datetime
    # Whole days until it expires (negative once it has).
    daysLeft: int


class SamlOut(BaseModel):
    # What the admin copies into their IdP.
    spEntityId: str
    acsUrl: str
    spMetadataUrl: str
    # What Janus read from the IdP's metadata.
    idpEntityId: str
    idpSsoUrl: str
    idpMetadataUrl: str
    certificates: list[CertificateOut]


class ScimTokenOut(BaseModel):
    id: str
    label: str
    hint: str
    createdAt: datetime
    lastUsedAt: datetime | None


class ScimTokenCreated(ScimTokenOut):
    # Shown once; only its hash is kept.
    token: str


class ScimTokenCreate(BaseModel):
    label: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""


class SsoSettingsOut(BaseModel):
    provider: Literal["none", "google", "microsoft", "saml"]
    enabled: bool
    allowPassword: bool
    jitEnabled: bool
    jitRole: str
    microsoftTenantId: str
    saml: SamlOut
    domains: list[DomainOut]
    # Whether Janus's own Google / Microsoft sign-in clients are set up on this server.
    googleReady: bool
    microsoftReady: bool
    redirectUri: str
    # What still stands between this company and switching single sign-on on.
    missing: list[str]
    canEdit: bool
    canRequire: bool
    canManageScim: bool
    scimBaseUrl: str
    scimTokens: list[ScimTokenOut]


class SsoSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["none", "google", "microsoft", "saml"] | None = None
    enabled: bool | None = None
    allowPassword: bool | None = None
    jitEnabled: bool | None = None
    jitRole: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] | None = None
    microsoftTenantId: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None
    ) = None
    # Either the IdP's metadata XML pasted in, or its URL (fetched now).
    samlMetadataXml: str | None = Field(default=None, max_length=512 * 1024)
    samlMetadataUrl: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None
    ) = None
    # The Owner's password (and 2-step code) again, to change who vouches for sign-ins.
    password: str | None = Field(default=None, max_length=128)
    code: str = Field(default="", max_length=20)
