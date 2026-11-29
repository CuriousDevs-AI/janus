from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator

from janus_api.imports.fields import OBJECT_ORDER

ObjectName = Literal["companies", "customers", "leads", "deals", "activities"]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class FieldOut(BaseModel):
    key: str
    label: str


class SystemOut(BaseModel):
    key: str
    name: str
    plugin: str
    objects: list[str]
    defaultObject: str
    exportSteps: list[str]
    # "oauth" | "api_key" | None: how this system connects for a direct pull.
    api: str | None
    apiAvailable: bool
    apiNote: str


class ObjectOut(BaseModel):
    key: str
    label: str
    fields: list[FieldOut]


class CatalogOut(BaseModel):
    systems: list[SystemOut]
    objects: list[ObjectOut]
    maxRows: int
    maxBytes: int
    undoDays: int


class PartOut(BaseModel):
    object: str
    label: str
    headers: list[str]
    sample: list[list[str]]
    rows: int
    mapping: dict[str, str]
    note: str = ""


class PartCounts(BaseModel):
    created: int = 0
    merged: int = 0
    skipped: int = 0
    errors: int = 0
    warnings: int = 0


class Choice(BaseModel):
    value: str
    count: int
    target: str | None = None
    matched: bool = False


class PartPreview(PartCounts):
    owners: list[Choice] = []
    stages: list[Choice] = []


class ImportOut(BaseModel):
    id: str
    system: str
    systemName: str
    origin: Literal["file", "api"]
    connectionId: str | None
    crmId: str | None
    crmName: str | None
    status: str
    statusLabel: str
    fileName: str
    objects: list[str]
    rowsTotal: int
    rowsDone: int
    counts: list[PartCounts]
    created: dict[str, int]
    undo: dict[str, Any] | None
    error: str | None
    createdBy: str | None
    createdAt: datetime
    finishedAt: datetime | None
    undoUntil: datetime | None
    undoneAt: datetime | None
    canUndo: bool


class ImportDetail(ImportOut):
    parts: list[PartOut]
    preview: list[PartPreview]
    options: dict[str, Any]
    stageTargets: dict[str, list[FieldOut]]
    members: list[FieldOut]
    fetchNote: str = ""


class ImportSettings(BaseModel):
    """What the admin chose on the mapping screen. Saving runs the dry run again."""

    mappings: list[dict[str, str]] = Field(default_factory=list, max_length=10)
    crmId: int | None = Field(default=None, ge=1)
    dedupe: Literal["merge", "skip"] = "merge"
    defaultOwnerId: str = Field(default="me", max_length=24)
    customerStage: Literal["new", "contacted", "qualified", "converted"] = "converted"
    ownerMap: dict[str, str] = Field(default_factory=dict)
    stageMap: dict[str, dict[str, str]] = Field(default_factory=dict)
    saveTemplate: bool = True

    @field_validator("ownerMap")
    @classmethod
    def small_owner_map(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 500:
            raise ValueError("Map at most 500 owners.")
        return {k.strip().casefold()[:120]: str(v)[:24] for k, v in value.items()}

    @field_validator("stageMap")
    @classmethod
    def small_stage_map(cls, value: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
        out = {}
        for obj, pairs in value.items():
            if obj not in ("leads", "deals") or len(pairs) > 500:
                raise ValueError("Stage maps are for leads and deals, up to 500 values each.")
            out[obj] = {k.strip().casefold()[:80]: str(v)[:40] for k, v in pairs.items()}
        return out

    @field_validator("mappings")
    @classmethod
    def small_mappings(cls, value: list[dict[str, str]]) -> list[dict[str, str]]:
        for mapping in value:
            if len(mapping) > 200:
                raise ValueError("A part has at most 200 columns.")
        return [{str(k)[:200]: str(v)[:40] for k, v in m.items()} for m in value]


class IssueOut(BaseModel):
    id: str
    part: int
    rowNumber: int
    severity: str
    message: str
    row: list[str]


class OAuthStart(BaseModel):
    label: Label | None = None
    dc: Literal["in", "us", "eu", "au", "jp", "cn", "sa", "ca"] = "in"


class OAuthUrl(BaseModel):
    url: str


class LeadSquaredConnect(BaseModel):
    label: Label | None = None
    host: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=120)]
    accessKey: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=200)
    ]
    secretKey: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=8, max_length=200)
    ]
    opportunityEvent: Annotated[str, StringConstraints(pattern=r"^\d{1,8}$")] | None = None


class FetchInput(BaseModel):
    objects: list[ObjectName] = Field(min_length=1, max_length=5)
    crmId: int | None = Field(default=None, ge=1)

    @field_validator("objects")
    @classmethod
    def ordered(cls, value: list[str]) -> list[str]:
        return [o for o in OBJECT_ORDER if o in set(value)]


class ImportConnectionOut(BaseModel):
    id: str
    plugin: str
    label: str
    status: str
    health: Literal["connected", "needs_attention", "disconnected"]
    healthReason: str
    detail: str
    lastError: str | None
    lastEventAt: datetime | None
    createdAt: datetime
