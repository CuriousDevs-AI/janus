"""What the Sequences API takes and returns."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Clock = Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
NumericId = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,17}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
StepKind = Literal["whatsapp", "email", "call", "task"]
Visibility = Literal["private", "company"]


class StopRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reply: bool = True
    meeting: bool = True
    dealWon: bool = True
    dealLost: bool = True
    stageChange: bool = False
    stages: list[Annotated[str, StringConstraints(max_length=30)]] = Field(
        default_factory=list, max_length=20
    )


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timezone: Annotated[str, StringConstraints(max_length=60)] | None = None
    windowStart: Clock | None = None
    windowEnd: Clock | None = None
    days: list[Annotated[int, Field(ge=0, le=6)]] | None = Field(
        default=None, min_length=1, max_length=7
    )
    businessDaysOnly: bool | None = None
    stopOn: StopRules | None = None
    whatsappNumberId: NumericId | None = None
    mailboxId: NumericId | None = None

    @model_validator(mode="after")
    def _window(self) -> "SettingsIn":
        if self.windowStart and self.windowEnd and self.windowEnd <= self.windowStart:
            raise ValueError("The send window must end after it starts.")
        return self


class SequenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    description: Annotated[str, StringConstraints(max_length=2000)] = ""
    visibility: Visibility = "company"
    settings: SettingsIn | None = None


class SequencePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    description: Annotated[str, StringConstraints(max_length=2000)] | None = None
    visibility: Visibility | None = None
    settings: SettingsIn | None = None


class StepConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # WhatsApp: the message sent while the customer's 24-hour window is open.
    text: Annotated[str, StringConstraints(max_length=4096)] = ""
    # WhatsApp template: the variable for each {{n}} in the template, in order.
    parameters: list[Annotated[str, StringConstraints(max_length=60)]] = Field(
        default_factory=list, max_length=20
    )
    # Email
    subject: Annotated[str, StringConstraints(max_length=300)] = ""
    threaded: bool = True
    # Call and task
    instructions: Annotated[str, StringConstraints(max_length=4000)] = ""
    priority: Literal["low", "normal", "high"] = "normal"
    dueInHours: int = Field(default=4, ge=1, le=720)
    waitForCompletion: bool = True


class StepIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: StepKind
    delayMinutes: int = Field(default=0, ge=0, le=60 * 24 * 90)
    templateId: NumericId | None = None
    config: StepConfig = Field(default_factory=StepConfig)


class StepsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: list[StepIn] = Field(max_length=25)


class Problem(BaseModel):
    code: str
    message: str
    stepIndex: int | None = None


class StepOut(BaseModel):
    id: str
    position: int
    kind: StepKind
    delayMinutes: int
    delayLabel: str
    templateId: str | None
    templateName: str | None
    templateStatus: str | None
    templateCategory: str | None
    config: StepConfig


class Counts(BaseModel):
    enrolled: int = 0
    active: int = 0
    paused: int = 0
    completed: int = 0
    stopped: int = 0
    failed: int = 0
    replied: int = 0
    whatsappSent: int = 0
    emailSent: int = 0
    tasksCreated: int = 0


class SequenceListItem(BaseModel):
    id: str
    name: str
    description: str
    status: str
    visibility: Visibility
    ownerId: str | None
    ownerName: str | None
    version: int
    stepKinds: list[str]
    counts: Counts
    canEdit: bool
    updatedAt: datetime


class SequenceOut(SequenceListItem):
    settings: dict[str, object]
    steps: list[StepOut]
    problems: list[Problem]
    enrolledOnOlderVersions: int
    liveOnCurrentVersion: int
    canEnroll: bool
    createdAt: datetime
    archivedAt: datetime | None


class TemplateOption(BaseModel):
    id: str
    name: str
    channel: str
    status: str
    approved: bool
    category: str | None
    language: str
    subject: str
    body: str
    placeholders: list[str]
    namedVariables: list[str]
    costPerMessage: float | None = None
    costCurrency: str | None = None


class NumberOption(BaseModel):
    id: str
    label: str
    channel: Literal["whatsapp", "email"]
    connected: bool
    isDefault: bool


class VariableOption(BaseModel):
    key: str
    label: str
    group: str
    sample: str


class StageOption(BaseModel):
    key: str
    label: str


class OptionsOut(BaseModel):
    templates: list[TemplateOption]
    numbers: list[NumberOption]
    variables: list[VariableOption]
    stages: list[StageOption]
    defaults: dict[str, object]


class PreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    position: int = Field(ge=0, le=24)
    leadId: NumericId | None = None
    # Preview the builder's unsaved steps instead of the saved ones.
    steps: list[StepIn] | None = Field(default=None, max_length=25)


class PreviewOut(BaseModel):
    kind: StepKind
    mode: Literal["template", "text", "email", "task"]
    subject: str
    body: str
    missing: list[str]
    sample: bool
    leadName: str | None


class EnrollIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    leadIds: list[NumericId] = Field(min_length=1, max_length=500)


class EnrolledLead(BaseModel):
    leadId: str
    name: str
    enrollmentId: str
    nextStepAt: datetime | None


class SkippedLead(BaseModel):
    leadId: str
    name: str
    reason: str
    message: str


class EnrollOut(BaseModel):
    added: list[EnrolledLead]
    skipped: list[SkippedLead]


class EnrollmentOut(BaseModel):
    id: str
    sequenceId: str
    sequenceName: str
    leadId: str
    leadName: str
    company: str
    contactId: str
    ownerId: str | None
    ownerName: str | None
    status: str
    stopReason: str | None
    stopLabel: str | None
    pauseReason: str | None
    currentStep: int
    stepsTotal: int
    currentKind: str | None
    waitingOnTask: bool
    nextStepAt: datetime | None
    lastStepAt: datetime | None
    enrolledAt: datetime
    completedAt: datetime | None
    stoppedAt: datetime | None
    source: str
    version: int
    canChange: bool


class EnrollmentPage(BaseModel):
    items: list[EnrollmentOut]
    nextAfterId: str | None
    total: int


class BulkAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[NumericId] = Field(min_length=1, max_length=200)
    action: Literal["pause", "resume", "stop"]


class BulkOut(BaseModel):
    changed: int
    unchanged: int


class ReasonCount(BaseModel):
    reason: str
    label: str
    count: int


class ReportStep(BaseModel):
    position: int
    kind: StepKind
    label: str
    reached: int
    sent: int
    delivered: int
    read: int
    replied: int
    failed: int
    skipped: int
    tasksCreated: int
    tasksDone: int
    # Email steps with open and click tracking (crm/email_tracking.py): emails sent tracked,
    # opened (any open, a machine's included), opened or clicked by a likely person, clicked.
    tracked: int = 0
    opened: int = 0
    openedLikelyHuman: int = 0
    clicked: int = 0
    clickedLikelyHuman: int = 0


class ChannelReport(BaseModel):
    channel: str
    sent: int
    replied: int
    failed: int


class ReportOut(BaseModel):
    counts: Counts
    replyRate: float | None
    stopReasons: list[ReasonCount]
    steps: list[ReportStep]
    channels: list[ChannelReport]
    olderVersions: int
    fromDate: str | None
    toDate: str | None


class QueueItem(BaseModel):
    activityId: str
    kind: Literal["call", "task"]
    subject: str
    instructions: str
    priority: str
    dueAt: datetime | None
    overdue: bool
    sequenceId: str
    sequenceName: str
    enrollmentId: str
    stepNumber: int
    leadId: str | None
    leadName: str
    company: str
    phone: str | None
    contactId: str | None
    doNotContact: bool
    assignedTo: str | None
    assignedName: str | None


class OutcomeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["connected", "no_answer", "call_back", "not_interested", "done"]
    note: Annotated[str, StringConstraints(max_length=2000)] = ""


class UnsubscribeInfo(BaseModel):
    company: str
    email: str
    unsubscribed: bool
