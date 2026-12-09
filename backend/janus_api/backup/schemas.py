from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class BackupOut(BaseModel):
    id: str
    kind: Literal["manual", "scheduled"]
    status: Literal["queued", "running", "ready", "failed", "deleted"]
    fileName: str
    fileBytes: int
    rows: int
    files: int
    tablesDone: int
    tablesTotal: int
    downloads: int
    error: str | None
    requestedBy: str | None
    createdAt: datetime
    finishedAt: datetime | None
    tables: dict[str, int] = Field(default_factory=dict)


class LeftOut(BaseModel):
    group: str
    reason: str
    tables: list[str]


class ScheduleOut(BaseModel):
    frequency: Literal["off", "daily", "weekly"]
    keep: int
    nextRunAt: datetime | None


class ScheduleIn(BaseModel):
    frequency: Literal["off", "daily", "weekly"]
    keep: int = Field(ge=1, le=30)


class BackupsOverview(BaseModel):
    backups: list[BackupOut]
    schedule: ScheduleOut
    leftOut: list[LeftOut]
    included: list[str]
    isSandbox: bool


class Reauth(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    code: str = Field(default="", max_length=20)


class DownloadPass(BaseModel):
    ticket: str
    expiresAt: datetime


class RestoreIn(BaseModel):
    mode: Literal["new_company", "replace"]
    # For "replace": the company's name, typed exactly, to confirm, and the Owner's password (and
    # 2-step code) again, as for a download: it overwrites every record since the backup.
    confirmName: str = Field(default="", max_length=200)
    password: str = Field(default="", max_length=128)
    code: str = Field(default="", max_length=20)


class CloseCopyIn(BaseModel):
    # The restored company's name, typed exactly, to confirm.
    confirmName: str = Field(max_length=200)


class JobOut(BaseModel):
    id: str
    kind: str
    status: Literal["queued", "running", "done", "failed"]
    targetCompanyId: str
    targetCompanyName: str
    backupId: str | None
    sample: bool
    rowsDone: int
    tablesDone: int
    tablesTotal: int
    result: dict[str, Any]
    error: str | None
    createdAt: datetime
    finishedAt: datetime | None
    # A company restored from a backup that its Owner, asking from the company it came from, may
    # still close (it is open to them, and the restore has ended).
    closable: bool = False


class SandboxIn(BaseModel):
    # A sample of the records (the newest few hundred of each, with what they point at) or all.
    records: Literal["sample", "all"] = "sample"


class SandboxOut(BaseModel):
    """This company's sandbox (or, inside a sandbox, the company it was copied from)."""

    isSandbox: bool
    sandbox: dict[str, Any] | None
    source: dict[str, Any] | None
    jobs: list[JobOut]
