from datetime import datetime
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

MemberStatus = Literal["active", "disabled"]
# A built-in role (owner, admin, manager, ...) or one of the company's own roles, by its name.
RoleName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class TenantOut(BaseModel):
    id: str
    name: str
    timezone: str
    role: str
    status: str


class BusinessHours(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")

    @model_validator(mode="after")
    def distinct_times(self) -> Self:
        if self.start == self.end:
            raise ValueError("Start and end must differ; overnight hours are allowed")
        return self


class WorkspaceOut(BaseModel):
    id: str
    name: str
    industry: str
    companySize: str
    timezone: str
    businessHours: BusinessHours
    defaultChannel: str


class OrganizationProfileOut(BaseModel):
    id: str
    name: str
    displayName: str
    legalName: str
    logoUrl: str
    website: str
    industry: str
    companySize: str
    country: str
    address: str
    timezone: str
    defaultLanguage: str
    dateFormat: str
    currency: str
    fiscalYearStart: str
    contactEmail: str
    contactPhone: str
    businessModel: str
    businessHours: BusinessHours
    defaultChannel: str


class OrganizationProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)] | None = None
    displayName: str | None = Field(default=None, max_length=160)
    legalName: str | None = Field(default=None, max_length=200)
    logoUrl: str | None = Field(default=None, max_length=500)
    website: str | None = Field(default=None, max_length=300)
    industry: str | None = Field(default=None, max_length=120)
    companySize: str | None = Field(default=None, max_length=80)
    country: str | None = Field(default=None, max_length=80)
    address: str | None = Field(default=None, max_length=500)
    timezone: str | None = None
    defaultLanguage: str | None = Field(default=None, max_length=10)
    dateFormat: str | None = Field(default=None, max_length=20)
    currency: str | None = Field(default=None, max_length=10)
    fiscalYearStart: str | None = Field(default=None, pattern=r"^\d{2}-\d{2}$", max_length=10)
    contactEmail: str | None = Field(default=None, max_length=320)
    contactPhone: str | None = Field(default=None, max_length=30)
    businessModel: str | None = Field(default=None, max_length=20)
    businessHours: BusinessHours | None = None
    defaultChannel: Literal["website_chat", "email", "whatsapp", "call"] | None = None

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError) as error:
                raise ValueError("Unknown timezone") from error
        return value


class WorkspaceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
        | None
    ) = None
    industry: str | None = Field(default=None, max_length=120)
    companySize: str | None = Field(default=None, max_length=80)
    timezone: str | None = None
    businessHours: BusinessHours | None = None
    defaultChannel: Literal["website_chat", "email", "whatsapp", "call"] | None = None

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError) as error:
                raise ValueError("Unknown timezone") from error
        return value

    @model_validator(mode="after")
    def nonempty_patch(self) -> Self:
        if not self.model_fields_set or any(
            getattr(self, key) is None for key in self.model_fields_set
        ):
            raise ValueError("Supply at least one non-null workspace field")
        return self


class InvitationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    role: RoleName


class InvitationOut(BaseModel):
    tenant: str
    role: str
    inviter: str


class PendingInvitationOut(BaseModel):
    id: str
    email: str
    role: str
    inviter_id: str
    created_at: datetime
    expires_at: datetime
    last_sent_at: datetime


class InvitationReceipt(BaseModel):
    id: str
    message: str


class MembershipUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: MemberStatus | None = None
    role: RoleName | None = None
    manager_id: int | None = None

    @model_validator(mode="after")
    def nonempty_patch(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Supply at least one field to update")
        return self


class MemberOut(BaseModel):
    id: str
    user_id: str
    name: str
    email: str
    avatar_url: str | None
    role: str
    status: str
    extra_permissions: list[str] = []
    manager_id: str | None = None
    last_active_at: datetime | None = None
    suspended_at: datetime | None = None
    suspended_by: str | None = None


class AccessEvent(BaseModel):
    """One change to who can get into the business, in words: who did what, and when."""

    at: datetime
    actor: str
    text: str
    kind: Literal["member", "invitation", "team", "sign_in"]


class WorkspaceAccess(BaseModel):
    permissions: list[str] = Field(default_factory=list, max_length=10)


class RoleOut(BaseModel):
    id: str
    name: str
    permissions: list[str]
    # Built-in roles are Janus's and read-only; the others are the company's own.
    builtIn: bool = True
    # Active people holding the role.
    members: int = 0


RoleLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=60)]


class RoleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: RoleLabel
    permissions: list[str] = Field(default_factory=list, max_length=80)


class RoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: RoleLabel | None = None
    permissions: list[str] | None = Field(default=None, max_length=80)

    @model_validator(mode="after")
    def nonempty_patch(self) -> Self:
        if self.name is None and self.permissions is None:
            raise ValueError("Supply a name or permissions to change")
        return self


class PermissionsOut(BaseModel):
    """Every permission a custom role may hold (the server refuses any other)."""

    permissions: list[str]


class MemberDirectoryEntry(BaseModel):
    """Lightweight member info for pickers (lead assignment, history labels)."""

    user_id: str
    name: str
    status: str = "active"


class TeamCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    description: str = Field(default="", max_length=1000)
    parent_id: int | None = None
    lead_id: int | None = None


class TeamUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    description: str | None = Field(default=None, max_length=1000)
    parent_id: int | None = None
    lead_id: int | None = None

    @model_validator(mode="after")
    def nonempty_patch(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Supply at least one field to update")
        return self


class TeamOut(BaseModel):
    id: str
    name: str
    description: str
    parent_id: str | None = None
    lead_id: str | None = None
    member_count: int
