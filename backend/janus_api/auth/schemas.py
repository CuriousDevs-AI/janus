from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    EmailStr,
    Field,
    HttpUrl,
    StringConstraints,
    field_validator,
)

from janus_api.core.security import validate_password
from janus_api.org.schemas import TenantOut

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
BusinessName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
]

Password = Annotated[str, AfterValidator(validate_password)]
# Stored in lower case: "Pankaj.N" signs up as "pankaj.n".
Username = Annotated[
    str,
    BeforeValidator(lambda value: value.strip().lower() if isinstance(value, str) else value),
    StringConstraints(pattern=r"^[a-z0-9._]{3,30}$"),
]
Token = Annotated[str, Field(min_length=20, max_length=512)]
Identifier = Annotated[int, Field(gt=0, le=2**63 - 1)]


class Signup(BaseModel):
    name: Name
    email: EmailStr
    password: Password
    username: Username | None = None
    # Optional: without it the first company is named after the person, and setup renames it.
    business_name: BusinessName | None = None


class Login(BaseModel):
    # The email, or the username chosen at signup.
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=320)]
    password: str = Field(min_length=1, max_length=128)


class EmailRequest(BaseModel):
    email: EmailStr


class TokenRequest(BaseModel):
    token: Token


class Refresh(BaseModel):
    refresh_token: Token


class ResetPassword(TokenRequest):
    new_password: Password


class ChangePassword(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: Password


class ChangeEmail(BaseModel):
    new_email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class DeleteAccount(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class SwitchTenant(BaseModel):
    tenant_id: Identifier


class AcceptInvitation(BaseModel):
    name: Name | None = None
    password: Password | None = None


class ProfileUpdate(BaseModel):
    name: Name | None = None
    phone: str | None = Field(default=None, pattern=r"^\+?[0-9 ()-]{7,32}$")
    avatar_url: HttpUrl | None = None
    timezone: str | None = None
    language: str | None = Field(default=None, pattern=r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")
    bio: str | None = Field(default=None, max_length=500)
    title: str | None = Field(default=None, max_length=120)
    status_text: str | None = Field(default=None, max_length=200)

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError) as error:
                raise ValueError("Unknown timezone") from error
        return value


class UserOut(BaseModel):
    id: str
    name: str
    email: str
    username: str | None = None
    phone: str | None
    avatar_url: str | None
    timezone: str
    language: str
    bio: str | None = None
    title: str | None = None
    status_text: str | None = None
    email_verified_at: datetime | None


class CrmBrief(BaseModel):
    id: str
    name: str
    slug: str
    isDefault: bool = False


class TwoStepState(BaseModel):
    enabled: bool = False
    # The company requires two-step sign-in; with it off, only setting it up is allowed.
    required: bool = False


class Me(BaseModel):
    user: UserOut
    tenant: TenantOut
    role: str
    permissions: list[str]
    tenants: list[TenantOut]
    crms: list[CrmBrief] = []
    twoStep: TwoStepState = TwoStepState()
    # What the company's plan does not include (billing.plans.ENTITLEMENTS): each key and the
    # name of the first plan that does. Screens show these locked, with the way to upgrade.
    locked: dict[str, str] = {}


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = 900


class SessionOut(BaseModel):
    id: str
    tenant_id: str
    device: str
    ip: str
    last_used_at: datetime
    created_at: datetime
    current: bool


class Sessions(BaseModel):
    # The most recently used, the current one first; `total` counts every live one.
    items: list[SessionOut]
    total: int


class Message(BaseModel):
    message: str


# --- Two-step sign-in and the company's sign-in policy (auth/two_step.py) ---

Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=6, max_length=20)]


class TwoStepChallenge(BaseModel):
    """The password was right and the account uses two-step sign-in: send a code with this."""

    two_step_required: bool = True
    challenge: str


class TwoStepLogin(BaseModel):
    challenge: str = Field(min_length=20, max_length=2048)
    # The authenticator's 6 digits, or a recovery code (XXXX-XXXX).
    code: Code


class PasswordOnly(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class TwoStepCode(BaseModel):
    code: Code


class TwoStepConfirmed(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    code: Code


class TwoStepStatus(BaseModel):
    enabled: bool
    enabledAt: datetime | None = None
    settingUp: bool
    recoveryCodesLeft: int
    requiredByCompany: bool


class TwoStepSetup(BaseModel):
    """Shown once: the key to type into an authenticator app, and the same as an otpauth link."""

    secret: str
    otpauthUri: str


class RecoveryCodes(BaseModel):
    """Shown once. Each signs in one time in place of the app's code."""

    codes: list[str]


class PersonBrief(BaseModel):
    name: str
    email: str


class SecurityPolicy(BaseModel):
    requireTwoStep: bool
    idleTimeoutMinutes: int | None
    withoutTwoStepCount: int
    # Up to 50 of them, by name.
    withoutTwoStep: list[PersonBrief]
    canRequireTwoStep: bool


class SecurityPolicyUpdate(BaseModel):
    requireTwoStep: bool | None = None
    idleTimeoutMinutes: int | None = None


class NetworkEntry(BaseModel):
    # An IPv4 or IPv6 address, or a CIDR range; checked in auth/ip_allowlist.py.
    cidr: str = Field(min_length=1, max_length=64)
    label: str = Field(default="", max_length=60)


class NetworkRules(BaseModel):
    enabled: bool
    entries: list[NetworkEntry]
    # The address this request came from, as the API sees it.
    currentIp: str
    currentIpAllowed: bool
    # True when no trusted proxy named the browser's address: the address is the direct peer's,
    # which behind the web app is the web server's own.
    addressSeenByServer: bool
    canEdit: bool
    maxEntries: int


class NetworkRulesUpdate(BaseModel):
    enabled: bool | None = None
    # The whole list, replacing the old one; leave out to keep it.
    entries: list[NetworkEntry] | None = Field(default=None, max_length=200)


class CompanySessionOut(BaseModel):
    id: str
    userId: str
    name: str
    email: str
    twoStep: bool
    device: str
    ip: str
    createdAt: datetime
    lastUsedAt: datetime
    current: bool


class CompanySessionsPage(BaseModel):
    items: list[CompanySessionOut]
    # Pass as ?before= for the next page; None when there are no more.
    nextBefore: str | None = None
