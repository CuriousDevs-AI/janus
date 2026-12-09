from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

WorkspaceType = Literal[
    "crm_sales",
    "hr_people",
    "finance_accounting",
    "projects_delivery",
    "customer_support",
    "operations_inventory",
    "it_infrastructure",
]
WorkspaceStatus = Literal["active", "archived"]
WorkflowStatus = Literal["draft", "active", "paused", "needs_attention", "archived"]
AgentStatus = Literal["draft", "active", "paused", "needs_attention", "archived"]


class SetupOut(BaseModel):
    businessName: str
    industry: str
    companySize: str
    timezone: str
    # Working hours as HH:MM, so the settings form starts from what was saved.
    businessHoursStart: str | None = None
    businessHoursEnd: str | None = None
    setupCompleted: bool
    completedSteps: list[str]
    nextStep: str | None


class SetupUpdate(BaseModel):
    businessName: Annotated[
        str | None, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
    ] = None
    industry: str | None = Field(default=None, max_length=120)
    companySize: str | None = Field(default=None, max_length=80)
    timezone: str | None = Field(default=None, max_length=80)
    businessHoursStart: str | None = Field(default=None, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    businessHoursEnd: str | None = Field(default=None, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    defaultChannel: str | None = Field(default=None, max_length=40)
    completedSteps: list[str] | None = Field(default=None, max_length=20)


class WorkspaceCreate(BaseModel):
    type: WorkspaceType
    name: Annotated[
        str | None, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
    ] = None
    description: str = Field(default="", max_length=1000)


class WorkspaceUpdate(BaseModel):
    name: Annotated[
        str | None, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
    ] = None
    description: str | None = Field(default=None, max_length=1000)
    status: WorkspaceStatus | None = None


class WorkspaceAccess(BaseModel):
    """Who can open a workspace, from role permissions plus extra access (business/access.py)."""

    people: int
    # Up to three names of those who run it (not the Owner), and how many there are in all.
    managers: list[str]
    managerCount: int
    # Whether the person asking can open it.
    canOpen: bool


class WorkspaceOut(BaseModel):
    id: str
    type: str
    name: str
    description: str
    status: str
    # "manager" when the person asking runs this workspace, else "member".
    accessLevel: str
    createdAt: datetime
    access: WorkspaceAccess | None = None


class WorkflowOut(BaseModel):
    id: str
    name: str
    description: str
    status: str
    trigger: dict[str, Any]
    actions: list[Any]
    requiresApproval: bool
    workspaceId: str | None
    folderId: str | None = None
    updatedAt: datetime | None = None
    # Why it would not run as it stands, in words for the person; empty when it is ready.
    problems: list[str] = Field(default_factory=list)
    # The published version events run (None until the first publish), and whether the draft
    # (trigger, actions, requiresApproval above) differs from it.
    liveVersion: int | None = None
    draftChanged: bool = False
    # Who runs act as (the last publisher), and who is told when runs fail.
    runAs: dict[str, str] | None = None
    ownerId: str | None = None
    ownerName: str | None = None
    failureStreak: int = 0
    pausedReason: str | None = None
    # Whether a step can message customers, so turning it on asks first.
    messagesCustomers: bool = False
    modules: list[str] = Field(default_factory=list)
    # Things to know before publishing that do not stop it (AI steps without the company's key).
    warnings: list[str] = Field(default_factory=list)


class VersionOut(BaseModel):
    version: int
    trigger: dict[str, Any]
    actions: list[Any]
    requiresApproval: bool
    runAs: dict[str, str]
    publishedBy: dict[str, str]
    publishedAt: datetime
    changeNote: str
    live: bool
    steps: int


class WorkflowStats(BaseModel):
    workflowId: str
    runs: int
    completed: int
    failed: int
    waiting: int
    lastRunAt: datetime | None
    lastError: str | None


class NoticeOut(BaseModel):
    id: str
    workflowId: str
    workflowName: str
    executionId: str | None
    kind: str
    message: str
    createdAt: datetime


class FolderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class FolderOut(BaseModel):
    id: str
    name: str
    count: int


class MoveToFolder(BaseModel):
    """The folder to file a workflow in, or null to unfile it."""

    model_config = ConfigDict(extra="forbid")
    folderId: int | None = None


class TemplateOut(BaseModel):
    id: str
    name: str
    description: str
    trigger: dict[str, Any]
    steps: list[Any]
    modules: list[str]
    # What the person chooses before it runs: "channel" for a Team Chat post, "project" for a task.
    needs: list[str] = Field(default_factory=list)


class WorkflowCreate(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    description: str = Field(default="", max_length=1000)
    trigger: dict[str, Any] = Field(default_factory=dict)
    actions: list[Any] = Field(default_factory=list, max_length=100)
    workspaceId: int | None = None
    # The workspace it is made in, by kind ("crm_sales", "hr_people"…): it belongs there.
    workspace: str | None = Field(default=None, max_length=40, pattern=r"^[a-z_]+$")
    folderId: int | None = None
    # As the editor: a workflow runs by itself unless it asks for approval (or has a Wait for
    # approval step).
    requiresApproval: bool = False
    ownerId: int | None = None


class WorkflowUpdate(BaseModel):
    name: Annotated[
        str | None, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
    ] = None
    description: str | None = Field(default=None, max_length=1000)
    status: WorkflowStatus | None = None
    trigger: dict[str, Any] | None = None
    actions: list[Any] | None = Field(default=None, max_length=100)
    requiresApproval: bool | None = None
    ownerId: int | None = None


class ExecutionOut(BaseModel):
    id: str
    workflowId: str
    # On the company-wide list: someone who only approves runs cannot read the workflows.
    workflowName: str | None = None
    status: str
    event: dict[str, Any]
    result: dict[str, Any]
    approvedBy: str | None
    createdAt: datetime
    completedAt: datetime | None
    # What the Runs tab shows: the record the run is about, and each step's outcome.
    recordRef: dict[str, Any] | None = None
    steps: list[dict[str, Any]] = Field(default_factory=list)
    startedAt: datetime | None = None
    endedAt: datetime | None = None
    version: int | None = None
    # The record in words ("Lead: Ramesh Traders") and where it opens, who the run acted as.
    subject: str | None = None
    link: str | None = None
    actedAs: str | None = None
    wakeAt: datetime | None = None
    error: str | None = None


class Department(BaseModel):
    id: str
    name: str
    head: str | None
    people: int


class StructureOut(BaseModel):
    # False when HR & People is not switched on: departments are kept there.
    hrOn: bool
    departments: list[Department]
    # People in HR whose department is none of the above.
    unplaced: int


class ReportSummary(BaseModel):
    leads: int
    openDeals: int
    wonDeals: int
    # None where deal value is hidden for the asker's CRM role (dealValueHidden); counts stay.
    pipelineValue: str | None
    dataSources: list[str]
    unavailable: list[str]
    dealValueHidden: bool = False


class PublishPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    changeNote: str = Field(default="", max_length=500)


RecordType = Literal["lead", "deal", "quote", "chat", "ticket", "spend", "credit_note"]


class TestPayload(BaseModel):
    """The real record to test the draft on; nothing the test does is kept."""

    model_config = ConfigDict(extra="forbid")
    recordType: RecordType | None = None
    recordId: int | None = None
    # Call the company's AI for AI steps (they say what they would do otherwise).
    tryAi: bool = False


class RejectPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="", max_length=500)


class RecordOption(BaseModel):
    id: str
    label: str
    detail: str = ""


class ExportOut(BaseModel):
    """One export of all the business's records (built by the worker, kept for 7 days)."""

    id: str
    status: Literal["queued", "running", "ready", "failed", "expired"]
    file_name: str
    file_bytes: int
    rows_done: int
    tables_done: int
    tables_total: int
    downloads: int
    error: str | None
    requested_by: str | None
    created_at: datetime
    finished_at: datetime | None
    expires_at: datetime | None
