"""Connecting Meta (Lead Ads, Messenger, Instagram Direct) from Plugins."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Purpose = Literal["leads", "messenger", "instagram"]
MetaId = Field(pattern=r"^[0-9]{1,40}$")


class MetaStatus(BaseModel):
    """What this Janus server can offer for Meta, honestly."""

    leads: bool
    messaging: bool
    whatsapp: bool
    reason: str
    graphVersion: str
    redirectUri: str
    humanAgent: bool
    # What the owner of this deployment needs from Meta (shown to admins, not secrets).
    permissions: dict[str, list[str]]


class LoginInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: Purpose


class LoginOut(BaseModel):
    url: str


class FinishInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=10, max_length=2048, pattern=r"^[A-Za-z0-9_.#-]+$")
    state: str = Field(min_length=20, max_length=600, pattern=r"^[A-Za-z0-9_.=-]+$")


class FormOut(BaseModel):
    id: str
    name: str
    status: str


class PageOut(BaseModel):
    pageId: str
    name: str
    canLeads: bool
    canMessage: bool
    instagram: str | None
    leads: bool
    formIds: list[str]
    forms: list[FormOut]
    status: str
    lastError: str | None
    backfilled: int
    backfillDone: bool


class ChannelOut(BaseModel):
    """A Messenger or Instagram account made (or found again) by a sign-in."""

    connectionId: str | None
    channel: str
    name: str
    ok: bool
    detail: str


class FinishOut(BaseModel):
    purpose: Purpose
    connectionId: str | None = None
    pages: list[PageOut] = Field(default_factory=list)
    channels: list[ChannelOut] = Field(default_factory=list)


class PageChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pageId: str = MetaId
    leads: bool
    formIds: list[str] = Field(default_factory=list, max_length=200)


class PagesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pages: list[PageChoice] = Field(max_length=500)
    backfill: bool = True


class BackfillOut(BaseModel):
    received: int
    more: bool
    detail: str


class PagesOut(BaseModel):
    pages: list[PageOut]
    backfill: BackfillOut | None = None
