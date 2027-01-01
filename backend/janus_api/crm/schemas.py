import re
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    HttpUrl,
    StringConstraints,
    field_validator,
    model_validator,
)

from janus_api.core import gst
from janus_api.core.gst import GstSlab
from janus_api.core.ids import IdText

# ---------------------------------------------------------------------------
# CRM Workspaces
# ---------------------------------------------------------------------------


# HSN (goods) or SAC (services): 4 to 8 digits. GST rates as Finance accepts them (core/gst.py).
Hsn = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\d{4,8}$")]


class CrmBrief(BaseModel):
    id: str
    name: str
    slug: str
    isDefault: bool = False


class CrmWorkspaceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=1000)
    pipelineStages: list[dict[str, object]] | None = None


class CrmWorkspaceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=1000)
    pipelineStages: list[dict[str, object]] | None = None
    winStage: str | None = Field(default=None, max_length=40)
    # How new leads from sources get an owner, and who is in the round-robin.
    assignmentMode: Literal["source_owner", "round_robin"] | None = None
    assignmentMembers: list[str] | None = Field(default=None, max_length=200)


class CrmWorkspaceOut(BaseModel):
    id: str
    name: str
    slug: str
    description: str
    pipelineStages: list[dict[str, object]]
    winStage: str
    isDefault: bool
    active: bool
    assignmentMode: str = "source_owner"
    assignmentMembers: list[str] = []
    leadCount: int = 0
    dealCount: int = 0
    # Who uses this CRM: its members, or, when it has none (open to everyone with CRM access), the
    # active people with CRM access. membersOpen says which.
    memberCount: int = 0
    membersOpen: bool = False
    createdByName: str | None = None
    createdAt: datetime
    updatedAt: datetime


class CrmMemberIn(BaseModel):
    """Who to add: a person (userId, as the members directory lists them) or a membership."""

    model_config = ConfigDict(extra="forbid")
    membershipId: str | None = Field(default=None, pattern=r"^\d{1,18}$")
    userId: str | None = Field(default=None, pattern=r"^\d{1,18}$")
    role: str | None = "member"


class CrmMemberUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str


class CrmMemberOut(BaseModel):
    id: str
    crmId: str
    membershipId: str
    userId: str | None = None
    memberName: str | None = None
    role: str
    createdAt: datetime


class CapturedContact(BaseModel):
    name: str = Field(default="", max_length=160)
    phone: str | None = Field(default=None, max_length=64)
    email: EmailStr | None = None
    company: str = Field(default="", max_length=200)
    requirement: str = Field(default="", max_length=4000)
    campaign: str | None = Field(default=None, max_length=200)
    recording_reference: str | None = Field(default=None, max_length=2048)
    recording_url: HttpUrl | None = Field(default=None, max_length=2048)


class ManualLeadIn(BaseModel):
    """An enquiry a person typed in: at least a phone number or an email is needed to reach them."""

    name: str = Field(default="", max_length=160)
    phone: str | None = Field(default=None, max_length=64)
    email: EmailStr | None = None
    company: str = Field(default="", max_length=200)
    requirement: str = Field(default="", max_length=4000)
    # Set to true after the user has seen and dismissed the duplicate warning.
    skipDuplicateCheck: bool = False
    # Someone else to own it from the start (a manager handing it on); empty: the person adding it.
    ownerId: str | None = Field(default=None, pattern=r"^\d{1,18}$")

    @field_validator("phone", "email", mode="before")
    @classmethod
    def blank_is_none(cls, value: object) -> object:
        # Forms send "" for a field left empty; that means no phone or no email, not a bad one.
        return None if isinstance(value, str) and not value.strip() else value


class ContactOut(BaseModel):
    id: str
    name: str
    phone: str | None
    email: str | None
    company: str
    whatsappOptIn: bool
    emailOptIn: bool = False
    doNotContact: bool
    consentSource: str | None
    consentUpdatedAt: datetime | None
    accountId: str | None = None
    # The billing profile in use: the company's when the person is in one ("company"), else the
    # person's own as an individual customer ("person"). Never two copies.
    billingOn: Literal["company", "person"] = "person"
    paymentTerms: str | None = None
    creditLimit: int | None = None
    gstin: str | None = None
    placeOfSupply: str | None = None
    archivedAt: datetime | None = None


def check_gstin(value: str | None) -> str | None:
    """A GSTIN as it is kept: trimmed, in capitals. Whether it is a real one (state code and
    check character) is checked by accounts.check_billing, so the reason reaches the person."""
    if value is None or not value.strip():
        return value
    return value.strip().upper()


def check_state(value: str | None) -> str | None:
    """A place of supply by the state list's name when it is one (an old name or a code is
    read too); anything else is refused by accounts.check_billing."""
    if value is None or not value.strip():
        return None if value is None else ""
    return gst.state_name(value) or value.strip()


class CustomerIn(BaseModel):
    """A customer added by hand: someone the team already deals with, not a new enquiry. A name
    and a mobile number or an email; the GST profile and tags are optional."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=160)
    phone: str | None = Field(default=None, max_length=64)
    email: EmailStr | None = None
    company: str = Field(default="", max_length=200)
    # Someone else to look after them (a manager handing on); empty: the person adding them.
    ownerId: str | None = Field(default=None, pattern=r"^\d{1,18}$")
    tagIds: list[Annotated[str, Field(pattern=r"^\d{1,18}$")]] = Field(
        default_factory=list, max_length=20
    )
    gstin: str | None = Field(default=None, max_length=20)
    placeOfSupply: str | None = Field(default=None, max_length=60)
    paymentTerms: str | None = Field(default=None, max_length=30)
    creditLimit: int | None = Field(default=None, ge=0)

    @field_validator("phone", "email", "gstin", "placeOfSupply", "paymentTerms", mode="before")
    @classmethod
    def blank_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("name")
    @classmethod
    def trimmed_name(cls, value: str) -> str:
        if len(value.strip()) < 2:
            raise ValueError("name")
        return value.strip()

    @field_validator("gstin")
    @classmethod
    def gstin_format(cls, value: str | None) -> str | None:
        return check_gstin(value)

    @field_validator("placeOfSupply")
    @classmethod
    def state_from_list(cls, value: str | None) -> str | None:
        return check_state(value)


class ContactUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", max_length=160)
    phone: str | None = Field(default=None, max_length=64)
    email: EmailStr | None = None
    company: str = Field(default="", max_length=200)
    # The billing profile. For a person in a company these are the company's (one GST profile
    # per company) and are saved on it; a GSTIN needs a company.
    paymentTerms: str | None = Field(default=None, max_length=30)
    creditLimit: int | None = Field(default=None, ge=0)
    gstin: str | None = Field(default=None, max_length=20)
    placeOfSupply: str | None = Field(default=None, max_length=60)

    @field_validator("gstin")
    @classmethod
    def gstin_format(cls, value: str | None) -> str | None:
        return check_gstin(value)

    @field_validator("placeOfSupply")
    @classmethod
    def state_from_list(cls, value: str | None) -> str | None:
        return check_state(value)


class ContactConsentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    whatsappOptIn: bool = False
    emailOptIn: bool = False
    doNotContact: bool = False
    # Where the permission came from (website form, signed order, call recording…); required to
    # grant any opt-in, so consent can be shown later (DPDP).
    consentSource: str | None = Field(default=None, max_length=80)


LeadSource = Literal[
    "website",
    "whatsapp",
    "email",
    "phone_call",
    "webhook",
    "api",
    "csv_import",
    "meta_lead_ads",
    "messenger",
    "instagram_dm",
    "indiamart",
    "manual",
    "referral",
    "booking_link",
]


class LeadOut(BaseModel):
    dealId: str | None = None
    id: str
    # What it came in as, from the lead source's label ("IndiaMART – Delhi branch").
    sourceLabel: str | None = None
    crmId: str | None = None
    customerId: str
    contactName: str
    phone: str | None
    email: str | None
    company: str
    whatsappOptIn: bool
    doNotContact: bool
    consentSource: str | None
    consentUpdatedAt: datetime | None
    source: LeadSource
    stage: str
    ownerId: str | None
    ownerName: str | None
    requirement: str
    requirementStatus: str = "received"
    campaign: str | None
    recordingReference: str | None
    recordingUrl: str | None
    createdAt: datetime
    lastActivityAt: datetime
    nextFollowUpOn: date | None = None
    lostCategory: str | None = None
    lostReason: str = ""
    lostAt: datetime | None = None
    # The stored lead score and grade (crm/scoring.py); None until the worker has scored it.
    score: int | None = None
    grade: Literal["hot", "warm", "cold"] | None = None


LeadStage = Literal[
    "new",
    "contacted",
    "qualified",
    "converted",
    "lost",
]


LostCategory = Literal[
    "price", "competitor", "no_budget", "no_response", "timing", "not_a_fit", "other"
]
LostNote = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]


def check_lost(
    stage: str, category: "LostCategory | None", note: str
) -> tuple["LostCategory | None", str]:
    """A lost lead or deal needs a reason; "other" needs a note. Anything else carries neither."""
    if stage != "lost":
        return None, ""
    if category is None and note:
        category = "other"  # A reason typed without choosing one, as older clients send.
    if category is None:
        raise ValueError("Choose why it was lost.")
    if category == "other" and not note:
        raise ValueError("Say why it was lost.")
    return category, note


class LeadUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", max_length=160)
    phone: str | None = Field(default=None, max_length=64)
    email: EmailStr | None = None
    company: str = Field(default="", max_length=200)
    requirement: str = Field(default="", max_length=4000)
    requirementStatus: str = Field(
        default="received", pattern=r"^(received|evaluating|available|customizing|fulfilled)$"
    )
    stage: LeadStage = "new"
    lostCategory: LostCategory | None = None
    lostReason: LostNote = ""

    @model_validator(mode="after")
    def loss_reason(self) -> "LeadUpdate":
        self.lostCategory, self.lostReason = check_lost(
            self.stage, self.lostCategory, self.lostReason
        )
        return self


DealStage = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=40,
        pattern=r"^[a-z][a-z0-9_-]{0,39}$",
    ),
]


class DealValues(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2, allow_inf_nan=False)
    stage: DealStage = "new"
    expectedCloseAt: date | None = None
    lostCategory: LostCategory | None = None
    lostReason: LostNote = ""

    @model_validator(mode="after")
    def loss_reason(self) -> "DealValues":
        self.lostCategory, self.lostReason = check_lost(
            self.stage, self.lostCategory, self.lostReason
        )
        return self


DealType = Literal["new", "renewal", "upsell", "cross_sell"]
ForecastCategory = Literal["auto", "pipeline", "best_case", "commit", "omitted"]


class DealUpdate(DealValues):
    # Left out: unchanged (a person whose role hides the deal value saves the rest of the deal).
    amount: Decimal | None = Field(  # type: ignore[assignment]
        default=None, ge=0, max_digits=14, decimal_places=2, allow_inf_nan=False
    )
    version: int = Field(ge=1, le=2**31 - 1)
    # Optional: not sent means unchanged. forecastCategory "auto" lets the stage decide it again.
    dealType: DealType | None = None
    nextStep: str | None = Field(default=None, max_length=500)
    forecastCategory: ForecastCategory | None = None


class DealStageTotal(BaseModel):
    stage: str
    count: int
    amount: str
    # Of these, the deals nobody owns yet, which a person's own pipeline figures leave out.
    unassignedCount: int = 0
    unassignedAmount: str = "0.00"


class DealBulkIn(BaseModel):
    """One change for many deals: a new owner, a new stage or a new expected close date."""

    model_config = ConfigDict(extra="forbid")
    ids: list[Annotated[str, StringConstraints(pattern=r"^\d{1,18}$")]] = Field(
        min_length=1, max_length=200
    )
    action: Literal["owner", "stage", "close_date"]
    ownerId: str | None = Field(default=None, pattern=r"^\d{1,18}$")
    stage: DealStage | None = None
    expectedCloseAt: date | None = None
    lostCategory: LostCategory | None = None
    lostReason: LostNote = ""

    @model_validator(mode="after")
    def needs_value(self) -> "DealBulkIn":
        if self.action == "stage" and not self.stage:
            raise ValueError("Choose the stage to move the deals to.")
        if self.action == "stage" and self.stage == "lost" and not self.lostCategory:
            raise ValueError("Say why these deals were lost.")
        if self.action == "close_date" and self.expectedCloseAt is None:
            raise ValueError("Choose the new close date.")
        return self


class DealBulkFailure(BaseModel):
    id: str
    reason: str


class DealBulkOut(BaseModel):
    changed: int
    failed: list[DealBulkFailure]


class DealOwnerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ownerId: str | None = Field(default=None, pattern=r"^\d{1,18}$")


class SplitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    userId: str = Field(pattern=r"^\d{1,18}$")
    sharePct: Decimal = Field(gt=0, le=100, max_digits=5, decimal_places=2)


class SplitsIn(BaseModel):
    """Everyone who gets credit for the deal; the shares add up to 100. Empty: all to the owner."""

    model_config = ConfigDict(extra="forbid")
    splits: list[SplitIn] = Field(default_factory=list, max_length=10)


class SplitOut(BaseModel):
    userId: str
    name: str
    sharePct: str
    amount: str


class DealOut(BaseModel):
    id: str
    crmId: str | None = None
    leadId: str
    customerId: str
    customerName: str
    company: str
    phone: str | None
    ownerId: str | None
    ownerName: str | None
    name: str
    amount: str
    stage: DealStage
    expectedCloseAt: date | None
    lostCategory: LostCategory | None = None
    lostReason: str
    lostAt: datetime | None = None
    wonAt: datetime | None = None
    closedAt: datetime | None = None
    dealType: str = "new"
    forecastCategory: str = "pipeline"
    # True when a person set the forecast category; otherwise the stage decides it.
    forecastCategoryLocked: bool = False
    nextStep: str | None = None
    requirement: str = ""
    requirementStatus: str = "received"
    version: int
    createdAt: datetime
    updatedAt: datetime


class OwnerChoice(BaseModel):
    user_id: str
    name: str
    status: str = "active"


class DealBillingOut(BaseModel):
    """Where a won deal stands with Finance, for the people selling it: no amounts."""

    # Finance & Accounting is switched on, so a won deal waits in its list of deals to invoice.
    financeOn: bool
    invoiceNumber: str | None = None
    waiting: bool = False


class DealEvent(BaseModel):
    id: str
    action: str
    userId: str | None
    userName: str | None = None
    details: dict[str, str | int | bool]
    createdAt: datetime


class LeadEvent(BaseModel):
    id: str
    action: str
    userId: str | None
    userName: str | None = None
    details: dict[str, str | int | bool]
    createdAt: datetime
    # The change in words where the screen cannot make them from the details (an assignment).
    summary: str = ""


class NoteIn(BaseModel):
    """A follow-up: what happened, and when to follow up next (empty for no date)."""

    model_config = ConfigDict(extra="forbid")

    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=2000)]
    nextFollowUpOn: date | None = None


class NoteOut(BaseModel):
    id: str
    body: str
    author: str | None
    nextFollowUpOn: date | None
    createdAt: datetime
    # What the note was written on: the lead, its deal, or the customer as a whole.
    about: Literal["lead", "deal", "customer"] = "lead"


class CustomerNoteIn(BaseModel):
    """A note on a customer record."""

    model_config = ConfigDict(extra="forbid")

    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=4000)]


class CustomerNoteOut(BaseModel):
    id: str
    body: str
    author: str | None
    createdAt: datetime
    # Written on the customer as a whole, or on one of their leads or deals.
    about: Literal["lead", "deal", "customer"] = "customer"
    leadId: str | None = None
    dealId: str | None = None
    nextFollowUpOn: date | None = None


class AssignIn(BaseModel):
    """Hands leads to one person, or to nobody with ownerId null. Up to 100 at a time."""

    model_config = ConfigDict(extra="forbid")

    leadIds: list[IdText] = Field(min_length=1, max_length=100)
    ownerId: IdText | None = None


class AssignOut(BaseModel):
    assigned: int
    ownerName: str | None


class CustomerListRow(BaseModel):
    """A customer in the paged customer list: contact info plus lead/deal summaries."""

    contactId: str
    name: str
    phone: str | None
    email: str | None
    company: str
    leadCount: int
    dealCount: int
    dealValue: str
    dealStage: str | None
    stage: str
    ownerId: str | None
    ownerName: str | None
    lastActivityAt: datetime | None
    nextFollowUpOn: date | None = None
    source: str | None = None
    tags: list["TagOut"] = []
    # The customer's own price book (Quotes, Price books), if a manager gave them one.
    priceBookName: str | None = None


class AccountInvoiceOut(BaseModel):
    id: str
    number: str
    invoiceDate: date
    dueDate: date
    total: str
    due: str


class CustomerAccountOut(BaseModel):
    """A customer's invoices, payments and dues. Amounts only where `full` (a role with money);
    otherwise how many invoices there are and how many are overdue."""

    full: bool
    invoices: int
    overdueInvoices: int = 0
    oldestOverdueDays: int = 0
    invoiced: str | None = None
    paid: str | None = None
    credited: str | None = None
    due: str | None = None
    overdue: str | None = None
    lastInvoiceOn: date | None = None
    latest: list[AccountInvoiceOut] = []


# ---------------------------------------------------------------------------
# Activities
# ---------------------------------------------------------------------------

ActivityKind = Literal["call", "meeting", "email", "task", "note"]
ActivityOutcome = Literal[
    "connected",
    "no_answer",
    "busy",
    "switched_off",
    "wrong_number",
    "call_back_later",
    "left_voicemail",
    "interested",
    "not_interested",
    "follow_up",
    "completed",
    "cancelled",
]
ActivityPriority = Literal["low", "normal", "high"]
ActivitySource = Literal["manual", "follow_up", "sequence", "automation", "ai"]
ActivityScope = Literal["mine", "team", "all"]
ActivityBucket = Literal["overdue", "today", "upcoming", "later", "no_date", "done"]


class ActivityNextStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: ActivityKind = "call"
    subject: str = Field(default="", max_length=500)
    dueAt: datetime | None = None
    allDay: bool = False


class ActivityIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: ActivityKind
    subject: str = Field(max_length=500)
    description: str = Field(default="", max_length=5000)
    leadId: IdText | None = None
    dealId: IdText | None = None
    contactId: IdText | None = None
    dueAt: datetime | None = None
    allDay: bool = False
    priority: ActivityPriority = "normal"
    assignedTo: str | None = None
    outcome: ActivityOutcome | None = None
    durationSeconds: int | None = Field(default=None, ge=0, le=86400)
    remindAt: datetime | None = None
    location: str = Field(default="", max_length=500)
    crmId: IdText | None = None
    # It already happened (a call made, a meeting held): logged as done, not added as a to-do.
    # Notes are always logged.
    done: bool = False


class ActivityUpdate(BaseModel):
    """PATCH body. Fields not in model_fields_set are skipped; fields explicitly
    sent as null clear the value (dueAt, assignedTo, remindAt, contactId)."""

    model_config = ConfigDict(extra="forbid")
    subject: str | None = Field(default=None, max_length=500)
    description: str | None = Field(default=None, max_length=5000)
    dueAt: datetime | None = None
    allDay: bool | None = None
    priority: ActivityPriority | None = None
    assignedTo: str | None = None
    outcome: ActivityOutcome | None = None
    durationSeconds: int | None = Field(default=None, ge=0, le=86400)
    remindAt: datetime | None = None
    location: str | None = Field(default=None, max_length=500)
    contactId: IdText | None = None


class ActivityCompleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: ActivityOutcome | None = None
    note: str = Field(default="", max_length=5000)
    durationSeconds: int | None = Field(default=None, ge=0, le=86400)
    next: ActivityNextStep | None = None


class ActivityRescheduleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dueAt: datetime
    allDay: bool = False


class ActivityBulkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[str] = Field(min_length=1, max_length=200)
    action: Literal["complete", "reassign", "reschedule", "delete"]
    assigneeId: IdText | None = None
    dueAt: datetime | None = None
    allDay: bool = False
    outcome: ActivityOutcome | None = None


class ActivityRecording(BaseModel):
    """The call's recording (callintel), when Janus has one: opens the call view."""

    id: str
    status: str
    statusLabel: str
    working: bool


class ActivityOut(BaseModel):
    id: str
    kind: str
    subject: str
    description: str
    leadId: str | None
    leadName: str | None = None
    dealId: str | None = None
    dealName: str | None = None
    contactId: str | None
    contactName: str | None = None
    contactPhone: str | None = None
    ownerId: str | None
    ownerName: str | None = None
    assignedTo: str | None = None
    assigneeName: str | None = None
    createdBy: str | None = None
    completedBy: str | None = None
    dueAt: datetime | None
    allDay: bool = False
    completedAt: datetime | None
    outcome: str | None
    outcomeNote: str = ""
    durationSeconds: int | None
    priority: str = "normal"
    source: str = "manual"
    rescheduleCount: int = 0
    remindAt: datetime | None = None
    nextActivityId: str | None = None
    crmId: str | None = None
    location: str = ""
    createdAt: datetime
    recording: ActivityRecording | None = None


class ActivitySummaryOut(BaseModel):
    overdue: int = 0
    today: int = 0
    upcoming: int = 0
    later: int = 0
    noDate: int = 0
    doneToday: int = 0


class ActivityKindStat(BaseModel):
    kind: str
    due: int
    done: int
    # Done in the period, planned or logged.
    logged: int


class ActivityAnalysisOut(BaseModel):
    days: int
    due: int
    doneOnTime: int
    doneLate: int
    missed: int
    onTimePct: int
    completionPct: int
    avgReschedules: float
    callsLogged: int
    callsConnected: int
    connectPct: int
    doneTotal: int
    byKind: list[ActivityKindStat]
    openByPriority: dict[str, int]


class ActivityHistoryEntry(BaseModel):
    id: str
    action: str
    userName: str | None
    # A short sentence: "Moved from 2 Dec, 4:00 PM to 3 Dec, 10:00 AM".
    text: str
    createdAt: datetime


class MorningSummaryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class MorningSummaryOut(BaseModel):
    enabled: bool


class ActivityTeamMemberOut(BaseModel):
    userId: str
    userName: str
    open: int = 0
    overdue: int = 0
    doneToday: int = 0
    doneWeek: int = 0
    completionPct: int = 0
    callsConnected: int = 0
    # New leads of theirs nobody has called, messaged or written a note on.
    toContact: int = 0


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------


class TagIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=50)
    color: str = Field(default="#6b7280", pattern=r"^#[0-9a-fA-F]{6}$")


class TagOut(BaseModel):
    id: str
    name: str
    color: str


class TagAttach(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tagId: IdText


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------


class ProductIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    sku: str | None = Field(default=None, max_length=50)
    description: str = Field(default="", max_length=5000)
    unitPrice: Decimal = Field(default=Decimal(0), ge=0, max_digits=14, decimal_places=2)
    unit: str = Field(default="unit", max_length=20)
    hsn: Hsn | None = None
    taxPct: GstSlab = Decimal(18)


class ProductUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    sku: str | None = Field(default=None, max_length=50)
    description: str | None = Field(default=None, max_length=5000)
    unitPrice: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    unit: str | None = Field(default=None, max_length=20)
    hsn: Hsn | None = None
    taxPct: GstSlab | None = None
    active: bool | None = None


class ProductOut(BaseModel):
    id: str
    name: str
    sku: str | None
    description: str
    unitPrice: str
    unit: str
    hsn: str | None = None
    taxPct: str
    active: bool
    createdAt: datetime


class ProductSummaryOut(BaseModel):
    """Counts over the whole catalogue, for the page header (the list itself is paged)."""

    total: int
    active: int
    inactive: int
    missingSku: int
    missingHsn: int
    averagePrice: str


class ProductBulkActiveIn(BaseModel):
    """Switch many products on or off in one request."""

    model_config = ConfigDict(extra="forbid")
    ids: list[Annotated[str, StringConstraints(pattern=r"^\d{1,18}$")]] = Field(
        min_length=1, max_length=500
    )
    active: bool


class ProductBulkActiveOut(BaseModel):
    updated: int


# ---------------------------------------------------------------------------
# Deal items
# ---------------------------------------------------------------------------


class DealItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    productId: IdText | None = None
    description: str = Field(default="", max_length=500)
    quantity: Decimal = Field(default=Decimal(1), gt=0, max_digits=10, decimal_places=2)
    # Not sent on a catalogue line: the price book's price for the quantity, else the catalogue's.
    unitPrice: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    discountPct: Decimal = Field(default=Decimal(0), ge=0, le=100, max_digits=5, decimal_places=2)
    # Not sent: the product's (or 18% and no code).
    hsn: Hsn | None = None
    gstRate: GstSlab | None = None
    unit: str | None = Field(default=None, max_length=10)


class DealItemUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str | None = Field(default=None, max_length=500)
    quantity: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    unitPrice: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    discountPct: Decimal | None = Field(default=None, ge=0, le=100, max_digits=5, decimal_places=2)
    hsn: Hsn | None = None
    gstRate: GstSlab | None = None
    unit: str | None = Field(default=None, max_length=10)


class DealItemOut(BaseModel):
    id: str
    productId: str | None
    productName: str | None = None
    description: str
    quantity: str
    unitPrice: str
    discountPct: str
    hsn: str | None = None
    unit: str | None = None
    gstRate: str = "18.00"
    lineTotal: str
    createdAt: datetime
    # The price book's price this line is measured against (None: not priced from a book), the
    # book, and the line's discount from it (a unit price below the book's counts as discount).
    listPrice: str | None = None
    priceBookId: str | None = None
    priceBookName: str | None = None
    bookDiscountPct: str | None = None
    # Above the deal owner's discount limit: the quote made from this deal needs approval.
    needsApproval: bool = False
    limitPct: str | None = None


class DealPriceOut(BaseModel):
    """The price a new catalogue line on this deal starts at, and where it came from."""

    productId: str
    quantity: str
    unitPrice: str
    listPrice: str | None
    catalogPrice: str
    priceBookId: str | None
    priceBookName: str | None
    # deal, customer, default or catalogue.
    source: str
    minQty: str | None
    note: str | None = None
    # The deal owner's discount limit: a line further below the book needs approval on the quote.
    limitPct: str | None = None


# ---------------------------------------------------------------------------
# Bulk operations
# ---------------------------------------------------------------------------


class BulkStageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    leadIds: list[IdText] = Field(min_length=1, max_length=100)
    stage: LeadStage
    lostCategory: LostCategory | None = None
    lostReason: LostNote = ""

    @model_validator(mode="after")
    def loss_reason(self) -> "BulkStageIn":
        self.lostCategory, self.lostReason = check_lost(
            self.stage, self.lostCategory, self.lostReason
        )
        return self


class BulkDeleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    leadIds: list[IdText] = Field(min_length=1, max_length=100)


class ContactBulkStageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contactIds: list[IdText] = Field(min_length=1, max_length=100)
    stage: LeadStage
    lostCategory: LostCategory | None = None
    lostReason: LostNote = ""

    @model_validator(mode="after")
    def loss_reason(self) -> "ContactBulkStageIn":
        self.lostCategory, self.lostReason = check_lost(
            self.stage, self.lostCategory, self.lostReason
        )
        return self


class ContactBulkAssignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contactIds: list[IdText] = Field(min_length=1, max_length=100)
    ownerId: IdText | None = None


class ContactBulkTagIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contactIds: list[Annotated[str, StringConstraints(pattern=r"^\d{1,18}$")]] = Field(
        min_length=1, max_length=100
    )
    tagId: str = Field(pattern=r"^\d{1,18}$")


class BulkResult(BaseModel):
    affected: int


class JourneyEvent(BaseModel):
    id: str
    action: str
    title: str
    detail: str
    userId: str | None
    userName: str | None = None
    createdAt: datetime


# ---------------------------------------------------------------------------
# Lead detail (360 view)
# ---------------------------------------------------------------------------


class LeadDetailOut(BaseModel):
    lead: LeadOut
    deal: DealOut | None = None
    notes: list[NoteOut] = []
    activities: list[ActivityOut] = []
    tags: list[TagOut] = []


# ---------------------------------------------------------------------------
# Contact detail (360 view)
# ---------------------------------------------------------------------------


class ContactLeadSummary(BaseModel):
    id: str
    crmId: str | None = None
    stage: str
    source: str
    requirement: str
    requirementStatus: str = "received"
    createdAt: datetime
    dealId: str | None = None
    dealName: str | None = None
    dealAmount: str | None = None
    dealStage: str | None = None


class LeadNoteWithLead(BaseModel):
    id: str
    leadId: str
    body: str
    author: str | None
    nextFollowUpOn: date | None
    createdAt: datetime
    about: Literal["lead", "deal"] = "lead"
    dealId: str | None = None


class ContactDetailOut(BaseModel):
    contact: ContactOut
    leads: list[ContactLeadSummary] = []
    notes: list[CustomerNoteOut] = []
    activities: list[ActivityOut] = []
    leadNotes: list[LeadNoteWithLead] = []
    # The cursor (after_id for GET /contacts/{id}/notes) of older notes than these, or None when
    # notes and leadNotes are all there is.
    notesAfterId: str | None = None
    tags: list[TagOut] = []
    totalDealValue: str = "0.00"
    openDealValue: str = "0.00"


# ---------------------------------------------------------------------------
# Lead source names
# ---------------------------------------------------------------------------


_SOURCE_LABELS: dict[str, str] = {
    "website": "Website",
    "whatsapp": "WhatsApp",
    "phone_call": "Phone Call",
    "webhook": "Webhook",
    "api": "API",
    "csv_import": "CSV Import",
    "meta_lead_ads": "Meta Lead Ads",
    "messenger": "Messenger",
    "instagram_dm": "Instagram Direct",
    "indiamart": "IndiaMart",
    "manual": "Manual",
    "referral": "Referral",
    "booking_link": "Booking link",
}


# ---------------------------------------------------------------------------
# Lead scoring
# ---------------------------------------------------------------------------


class ScoreReason(BaseModel):
    """One push up or down: "Came from IndiaMART" +10, "Quiet for 40 days" -12."""

    key: str
    label: str
    points: float


class LeadScoreOut(BaseModel):
    leadId: str
    score: int
    factors: dict[str, int | float]
    calculatedAt: datetime
    # Hot, warm or cold by the model's thresholds; None until scored with a model (old rows).
    grade: Literal["hot", "warm", "cold"] | None = None
    # Why this score: the three biggest pushes, largest first.
    reasons: list[ScoreReason] = []
    # rules, learned or blend: how it was really made (learned falls back to rules without one).
    method: str = "rules"
    rulesScore: int | None = None
    learnedScore: int | None = None
    modelVersion: int = 0


class BulkScoreResult(BaseModel):
    queued: int  # open leads the worker will rescore in the background


# ---------------------------------------------------------------------------
# Sales targets & forecasting
# ---------------------------------------------------------------------------


class TargetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ownerId: IdText | None = None
    period: str = Field(pattern=r"^\d{4}-\d{2}$")
    targetAmount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)


class TargetOut(BaseModel):
    id: str
    ownerId: str | None
    ownerName: str | None = None
    period: str
    targetAmount: str
    createdAt: datetime


class StageBreakdownItem(BaseModel):
    stage: str
    count: int
    value: str
    weight: float
    weightedValue: str


class ForecastDeal(BaseModel):
    id: str
    name: str
    amount: str
    stage: str
    owner: str | None
    expectedCloseAt: date | None


class ForecastBucket(BaseModel):
    count: int
    value: str
    deals: list[ForecastDeal] = []


class ForecastOut(BaseModel):
    period: str
    targetAmount: str
    # Where the target came from: "person", "workspace", "company", "people" (the sum of the goals
    # of the people in view) or "" when none is set.
    targetOf: str = ""
    weightedPipeline: str
    wonToDate: str
    gap: str
    stageBreakdown: list[StageBreakdownItem] = []
    # Won so far plus the deals closing this month marked Commit.
    commit: str = "0.00"
    # Commit plus the deals closing this month marked Best case.
    bestCase: str = "0.00"
    # Open deals whose close date has passed before this month: they need a new date or a decision.
    slipped: ForecastBucket = ForecastBucket(count=0, value="0.00")
    # Open deals with no close date: in no month's forecast until one is set.
    undated: ForecastBucket = ForecastBucket(count=0, value="0.00")


class RepAttainmentOut(BaseModel):
    ownerId: str | None
    name: str
    targetAmount: str
    wonAmount: str
    # None when the person has no target for the month: nothing to measure against.
    attainmentPct: str | None
    weightedPipeline: str


# ---------------------------------------------------------------------------
# Custom fields
# ---------------------------------------------------------------------------

CustomFieldEntityType = Literal["lead", "contact", "deal"]
CustomFieldType = Literal[
    "text", "number", "date", "select", "multiselect", "email", "phone", "url"
]


class CustomFieldDefIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entityType: CustomFieldEntityType
    fieldName: str = Field(min_length=1, max_length=100)
    fieldType: CustomFieldType
    # A dropdown's choices, as a list ("Cotton", "Silk"); older callers sent {"options": [...]}.
    fieldOptions: list[str] | dict[str, object] | None = None
    required: bool = False
    sortOrder: int = Field(default=0, ge=0)


class CustomFieldDefUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fieldName: str | None = Field(default=None, min_length=1, max_length=100)
    fieldType: CustomFieldType | None = None
    fieldOptions: list[str] | dict[str, object] | None = None
    required: bool | None = None
    sortOrder: int | None = Field(default=None, ge=0)
    active: bool | None = None


class CustomFieldDefOut(BaseModel):
    id: str
    entityType: str
    fieldName: str
    fieldType: str
    fieldOptions: dict[str, object] | None
    # The dropdown's choices, ready to show.
    options: list[str] = []
    required: bool
    sortOrder: int
    active: bool
    createdAt: datetime


class CustomFieldValueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    valueText: str | None = None
    valueNumber: Decimal | None = None
    valueDate: date | None = None


class CustomFieldValueOut(BaseModel):
    fieldDefId: str
    fieldName: str
    fieldType: str
    valueText: str | None
    valueNumber: str | None
    valueDate: date | None


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------


class AttachmentOut(BaseModel):
    id: str
    entityType: str
    entityId: str
    filename: str
    contentType: str
    sizeBytes: int
    uploadedBy: str
    createdAt: datetime
    # 'file' (download at /attachments/{id}/file) or 'link' (open url).
    kind: str = "file"
    url: str | None = None
    note: str = ""
    category: str | None = None
    uploadedByName: str | None = None


class AttachmentLinkIn(BaseModel):
    """A link to a document kept elsewhere (Drive, OneDrive, a portal), filed on a CRM record."""

    title: str = Field(min_length=3, max_length=255)
    url: str = Field(min_length=10, max_length=2048, pattern=r"^https?://\S+$")
    note: str = Field(default="", max_length=2000)
    category: str | None = Field(default=None, max_length=40)

    @field_validator("title", "url", "note", mode="before")
    @classmethod
    def strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


# ---------------------------------------------------------------------------
# Web forms
# ---------------------------------------------------------------------------


class WebFormFieldConfig(BaseModel):
    name: str
    label: str
    type: str = "text"
    required: bool = False
    mapTo: str | None = None


_THANK_YOU = re.compile(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[^\s\x00-\x1f\x7f]*)?$")


def thank_you_url(value: str | None) -> str | None:
    """A web form's thank-you page: an absolute http(s) address (the company's own site), never
    javascript: or a relative path. Blank clears it."""
    if value is None or not value.strip():
        return None
    value = value.strip()
    if len(value) > 500 or not _THANK_YOU.fullmatch(value):
        raise ValueError("Give the full thank-you page address, like https://www.example.in/thanks")
    return value


ThankYouUrl = Annotated[str | None, AfterValidator(thank_you_url)]


class WebFormIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9][a-z0-9\-]*$")
    fieldsConfig: list[WebFormFieldConfig] = Field(default_factory=list)
    redirectUrl: ThankYouUrl = None
    notifyEmail: EmailStr | None = None


class WebFormUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    fieldsConfig: list[WebFormFieldConfig] | None = None
    redirectUrl: ThankYouUrl = None
    notifyEmail: EmailStr | None = None
    active: bool | None = None


class WebFormOut(BaseModel):
    id: str
    name: str
    slug: str
    fieldsConfig: list[dict[str, object]]
    redirectUrl: str | None
    notifyEmail: str | None
    active: bool
    submissionCount: int
    createdBy: str
    createdAt: datetime
    updatedAt: datetime


class WebFormSubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: dict[str, str]


class WebFormSubmitOut(BaseModel):
    receiptId: str
    duplicate: bool = False
    message: str = "Thank you for your submission"
    # Where the visitor goes next, when the form has a thank-you page.
    redirectUrl: str | None = None


# ---------------------------------------------------------------------------
# Duplicate detection
# ---------------------------------------------------------------------------


class DuplicateEntity(BaseModel):
    id: str
    name: str
    phone: str | None = None
    email: str | None = None
    company: str | None = None
    leadCount: int = 0


class DuplicateGroupOut(BaseModel):
    id: str
    entityType: str
    matchField: str
    matchValue: str
    entityIds: list[str]
    entities: list[DuplicateEntity] = []
    status: str
    mergedIntoId: str | None
    createdAt: datetime
    resolvedAt: datetime | None


class DuplicateScanOut(BaseModel):
    scannedAt: datetime | None  # when customers were last checked; None before the first check
    scanning: bool  # a check is waiting or running


class MergeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    winnerId: IdText


class MergeResult(BaseModel):
    merged: int
    winnerId: str


# Contact entries (feedback / issues)
# ---------------------------------------------------------------------------

FeedbackStatus = Literal["received", "reviewing", "responded", "closed"]
IssueStatus = Literal["reported", "assigned", "working", "fixed", "closed"]
EntryPriority = Literal["low", "normal", "high", "urgent"]


class ContactEntryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entryType: Literal["feedback", "issue"]
    subject: str = Field(min_length=2, max_length=300)
    body: str = Field(default="", max_length=5000)
    priority: EntryPriority = "normal"
    assignedTo: str | None = Field(default=None, max_length=160)


class ContactEntryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str | None = Field(default=None, min_length=2, max_length=300)
    body: str | None = Field(default=None, max_length=5000)
    status: str | None = Field(default=None, max_length=20)
    priority: EntryPriority | None = None
    assignedTo: str | None = Field(default=None, max_length=160)


class ContactEntryOut(BaseModel):
    id: str
    contactId: str
    entryType: str
    subject: str
    body: str
    status: str
    priority: str
    assignedTo: str | None
    createdBy: str | None
    resolvedAt: datetime | None
    createdAt: datetime


class LeadSummaryOut(BaseModel):
    """Counts for the lead list header, over every lead in view (not one page)."""

    total: int
    new: int
    active: int
    qualified: int
    converted: int
    lost: int
    overdue: int
    dueToday: int
    unassigned: int
    qualifyRate: int
    conversionRate: int


class CustomerSummaryOut(BaseModel):
    """Counts for the customer list header, over every customer in view (not one page)."""

    total: int
    active: int
    overdueFollowUps: int
    dueToday: int
    openDeals: int
    openDealValue: str
    needsAttention: int
    unassigned: int
    # Open deals in the unassigned pool that the pipeline figures leave out (a rep's own view).
    unassignedDeals: int = 0
    unassignedDealValue: str = "0.00"


class AccountIn(BaseModel):
    """A company customer. Only fields sent are changed; null clears an optional field."""

    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    gstin: str | None = Field(default=None, max_length=20)
    placeOfSupply: str | None = Field(default=None, max_length=60)
    paymentTerms: str | None = Field(default=None, max_length=30)
    creditLimit: int | None = Field(default=None, ge=0)
    industry: str | None = Field(default=None, max_length=80)
    website: str | None = Field(default=None, max_length=200)
    ownerId: IdText | None = None

    @field_validator("gstin")
    @classmethod
    def gstin_format(cls, value: str | None) -> str | None:
        return check_gstin(value)

    @field_validator("placeOfSupply")
    @classmethod
    def state_from_list(cls, value: str | None) -> str | None:
        return check_state(value)


class AccountRow(BaseModel):
    id: str
    name: str
    gstin: str | None
    ownerId: str | None
    ownerName: str | None
    contacts: int
    openDeals: int
    openValue: str
    wonValue: str
    lastActivityAt: datetime | None


class AccountContact(BaseModel):
    id: str
    name: str
    phone: str | None
    email: str | None


class AccountOut(AccountRow):
    placeOfSupply: str | None
    paymentTerms: str | None
    creditLimit: int | None
    industry: str
    website: str
    people: list[AccountContact]


class ContactAccountLink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accountId: IdText | None = None
