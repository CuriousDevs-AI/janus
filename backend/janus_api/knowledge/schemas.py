from typing import Annotated, Literal

from pydantic import BaseModel, StringConstraints

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
SourceType = Literal["file", "url", "text", "fact"]
Status = Literal["processing", "ready", "failed", "outdated", "needs_review"]


class Person(BaseModel):
    id: str
    name: str


class SourceOut(BaseModel):
    id: str
    type: SourceType
    name: str
    format: str | None
    status: Status
    error: str | None
    internal: bool
    url: str | None
    filename: str | None
    sizeBytes: int | None
    passages: int
    version: int
    # AI answers that were given one of its passages in the last 30 days.
    usedIn30Days: int
    createdBy: Person | None
    updatedBy: Person | None
    createdAt: str
    updatedAt: str
    refreshedAt: str | None


class PassageOut(BaseModel):
    id: str
    index: int
    where: str | None
    text: str


class SourceDetail(SourceOut):
    # Facts and pasted text as written (others: the text read, first 20,000 characters).
    content: str | None
    passageList: list[PassageOut]
    passagesShown: int


class Limits(BaseModel):
    maxFileBytes: int
    usedBytes: int
    maxCompanyBytes: int
    sources: int
    maxSources: int
    requireReview: bool
    canManage: bool
    aiConfigured: bool


class SourcesOut(BaseModel):
    sources: list[SourceOut]
    limits: Limits


class TextIn(BaseModel):
    name: Name
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100000)]
    internal: bool = False


class FactIn(BaseModel):
    # A one-line fact, or a question and its answer.
    question: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""
    answer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=2000)]
    internal: bool = False


class UrlIn(BaseModel):
    url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=1000)]
    name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""
    internal: bool = False


class SourcePatch(BaseModel):
    name: Name | None = None
    internal: bool | None = None
    # Facts and pasted text only: their new words (re-indexed at once).
    body: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100000)]
        | None
    ) = None


class ReviewIn(BaseModel):
    requireReview: bool


class SearchIn(BaseModel):
    q: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class HitOut(BaseModel):
    sourceId: str
    sourceName: str
    sourceType: SourceType
    passageId: str
    where: str | None
    url: str | None
    internal: bool
    text: str
    score: float


class SearchOut(BaseModel):
    q: str
    words: list[str]
    hits: list[HitOut]


class Citation(BaseModel):
    # S1, S2 … for knowledge; P1 … for a catalogue product.
    ref: str
    kind: Literal["knowledge", "product"]
    name: str
    where: str | None
    sourceId: str | None
    passageId: str | None


class AskOut(BaseModel):
    q: str
    answer: str | None
    # Why there is no answer: nothing matched, or no AI key.
    reason: Literal["not_found", "ai_not_configured"] | None
    sources: list[Citation]
    words: list[str]
    hits: list[HitOut]


class SuggestOut(BaseModel):
    text: str
    sources: list[Citation]
