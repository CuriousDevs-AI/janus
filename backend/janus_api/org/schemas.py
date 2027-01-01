from datetime import datetime
from typing import Annotated, Any, Literal, Self, get_args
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


# How the company writes dates and numbers. Janus is in English only, so the language setting
# chooses the number and date style (en-IN groups by lakh and crore), not a translation.
DateFormat = Literal["DD/MM/YYYY", "MM/DD/YYYY", "YYYY-MM-DD"]
NumberLocale = Literal["en-IN", "en-GB", "en-US"]
DATE_FORMATS: tuple[str, ...] = get_args(DateFormat)
NUMBER_LOCALES: tuple[str, ...] = get_args(NumberLocale)


def number_locale(stored: str | None) -> str:
    """The stored language as a number style; "en" (the column's default) and anything unknown
    read as English (India)."""
    return stored if stored in NUMBER_LOCALES else "en-IN"


def date_format(stored: str | None) -> str:
    return stored if stored in DATE_FORMATS else "DD/MM/YYYY"


class TenantOut(BaseModel):
    id: str
    name: str
    timezone: str
    role: str
    status: str
    # Read by the app's formatting helpers. Books are kept in rupees, so currency is INR today.
    dateFormat: str = "DD/MM/YYYY"
    locale: str = "en-IN"
    currency: str = "INR"
    # A sandbox copy of another company (backup/sandbox.py): nothing is sent from it.
    sandbox: bool = False
    # Made by restoring a backup into a new company: a copy, until the Owner closes it.
    restored: bool = False
    # Their role here holds portfolio:read, so the Portfolio opens and shows this company.
    portfolio: bool = False


class BusinessHours(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")

    @model_validator(mode="after")
    def distinct_times(self) -> Self:
        if self.start == self.end:
            raise ValueError("Start and end must differ; overnight hours are allowed")
        return self


def business_hours_of(stored: dict[str, Any] | None) -> BusinessHours:
    """The tenant's business_hours JSON also keeps the setup wizard's finished steps; read only
    the hours from it."""
    stored = stored or {}
    return BusinessHours(start=stored.get("start", "09:00"), end=stored.get("end", "18:00"))


class WorkspaceOut(BaseModel):
    id: str
    name: str
    industry: str
    companySize: str
    timezone: str
    businessHours: BusinessHours
    defaultChannel: str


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
    # The member who takes over what a switched-off person still has open.
    handover_to: int | None = Field(default=None, ge=1, le=2**63 - 1)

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


class MemberWork(BaseModel):
    """What someone still has open, to hand over when they leave."""

    leads: int
    deals: int
    tasks: int
    quotes: int
    chats: int
    tickets: int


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
