import json
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Kind = Literal[
    "employee",
    "leave",
    "attendance",
    "document",
    "document_extra",
    "onboarding",
    "expense",
    "expense_evidence",
    "regularisation",
    "letter",
    "review",
    "policy_question",
    "leave_adjustment",
    "acknowledgement",
    "exit",
    "career",
    "candidate",
    "candidate_detail",
    "onboarding_note",
    "payroll_issue",
    "whatsapp",
    "signature",
    "compliance",
    "audit",
    "import",
    "filing",
    "config",
    "payroll_run",
    "loan",
    "asset_request",
    "training_program",
    "training",
    "roster",
    "shift_swap",
    "tax_declaration",
    "exit_interview",
]
Key = str


class RecordIn(BaseModel):
    """A record to save. `expected_version` is the version this copy was based on; 0 if new."""

    model_config = ConfigDict(extra="forbid")
    data: dict[str, Any]
    expected_version: int = Field(ge=0)

    @field_validator("data")
    @classmethod
    def small(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(value)) > 32_000:
            raise ValueError("An HR record can be at most 32 KB.")
        return value


class RecordOut(BaseModel):
    kind: Kind
    key: str
    version: int
    data: dict[str, Any]


class BatchIn(BaseModel):
    """A first upload of HR records that so far lived only in an HR admin's browser, by kind."""

    model_config = ConfigDict(extra="forbid")
    records: dict[Kind, list[dict[str, Any]]] = Field(default_factory=dict)

    @field_validator("records")
    @classmethod
    def bounded(cls, value: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
        if sum(len(items) for items in value.values()) > 100_000:
            raise ValueError("Upload at most 100,000 HR records at once.")
        return value


class RecordsOut(BaseModel):
    """What this person may see, by kind. `me` is their own employee record's id, by email."""

    me: str | None
    admin: bool
    seeded: bool
    records: dict[str, list[RecordOut]]


# ---- Payroll -------------------------------------------------------------------------------

RunStatus = Literal["none", "draft", "review", "approved", "locked"]
RUN_STATUSES = ("none", "draft", "review", "approved", "locked")
PayrollAction = Literal["start", "submit", "return", "approve", "lock", "reopen"]


class PayLineOut(BaseModel):
    """One person's pay for a month, in whole rupees. `net` is the pay after the deductions the law
    makes; `payable` also has their expense claims and takes the loan instalment."""

    employeeId: str
    name: str
    paidDays: int
    totalDays: int
    unpaidDays: int
    basic: int
    hra: int
    special: int
    gross: int
    pf: int
    esi: int
    pt: int
    # Null where TDS is left to the accountant (the old tax regime).
    tds: int | None
    net: int
    claims: int
    loan: int
    payable: int
    # Null when it is not on the person's record.
    pan: str | None
    uan: str | None
    bank: str | None
    note: str | None


class PayrollLineOut(PayLineOut):
    previousNet: int | None


class PayslipOut(PayLineOut):
    month: str


class PayrollStepOut(BaseModel):
    action: str
    by: str
    at: str
    reason: str = ""


class PayrollMonthOut(BaseModel):
    month: str
    status: RunStatus
    lines: list[PayrollLineOut]
    # People on the payroll with no pay on record, so with no payslip.
    withoutPay: list[str]
    mayApprove: bool
    changedSinceApproval: bool
    posted: bool
    steps: list[PayrollStepOut]


class StatutoryPfOut(BaseModel):
    """Provident fund on one person's wages, or on everyone's, in whole rupees."""

    wages: int
    employee: int
    employer: int
    eps: int
    edli: int
    admin: int


class StatutoryLineOut(BaseModel):
    employeeId: str
    name: str
    paidDays: int
    totalDays: int
    unpaidDays: int
    gross: int
    # Null when it is not on the person's record.
    uan: str | None
    esiNumber: str | None
    pan: str | None
    # Null when none is deducted.
    pf: StatutoryPfOut | None
    esi: int
    esiEmployer: int
    pt: int
    branch: str
    # Null where payroll has no professional tax rule for the branch.
    ptState: str | None
    # Null where TDS is left to the accountant (the old tax regime).
    tds: int | None
    # From the payslips Janus has for the financial year, this month included.
    grossThisYear: int
    tdsThisYear: int


class StatutoryQuarterOut(BaseModel):
    quarter: int
    tds: int
    monthsLocked: int


class StatutoryFilingOut(BaseModel):
    key: str
    label: str
    # The payroll month it is for (2026-12).
    month: str
    dueOn: date
    status: Literal["filed", "overdue", "due_soon", "upcoming"]
    # What the month's payroll makes due, in rupees.
    amount: int
    filedOn: date | None
    acknowledgement: str | None
    paid: int | None
    filedBy: str | None


class StatutoryMonthOut(BaseModel):
    month: str
    status: RunStatus
    lines: list[StatutoryLineOut]
    pfTotal: StatutoryPfOut
    quarters: list[StatutoryQuarterOut]
    filings: list[StatutoryFilingOut]


class StatutoryFilingsOut(BaseModel):
    filings: list[StatutoryFilingOut]
    # Months whose amounts are final.
    lockedMonths: list[str]


class StatutoryFiledIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filedOn: date
    acknowledgement: str | None = Field(default=None, max_length=60)
    paid: int | None = Field(default=None, ge=0, le=10_000_000_000)


class PayrollStepIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="", max_length=300)


class SettlementOut(BaseModel):
    month: str
    line: PayLineOut | None
    # That month's payroll is locked, so its salary is already paid.
    paidInPayroll: bool
    loanOutstanding: int
    claimsApproved: int


# ---- Files and equipment -------------------------------------------------------------------


class FileOut(BaseModel):
    key: str
    name: str
    mime: str
    size: int


class AssetRequestOut(BaseModel):
    id: str
    employeeName: str
    category: str
    reason: str
    urgency: str
    status: str
    requestedAt: str


class AssetRequestMove(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["it_processing", "issued"]


class MyAssetOut(BaseModel):
    id: str
    name: str
    category: str
    serial: str
