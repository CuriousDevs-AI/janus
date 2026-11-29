"""Pydantic schemas for channel management API."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ParameterIn(BaseModel):
    position: int
    paramName: str = Field(max_length=100)
    crmField: str = Field(max_length=100)
    sampleValue: str = Field(default="", max_length=500)
    fallbackValue: str = Field(default="", max_length=500)


class SyncResult(BaseModel):
    updated: int


class TemplateAnalytics(BaseModel):
    sent: int = 0
    delivered: int = 0
    read: int = 0
    failed: int = 0
    total: int = 0


class SuppressionEntryOut(BaseModel):
    id: str
    channel: str
    recipient: str
    reason: str
    source: str | None = None
    createdAt: str


class OutboundMessageOut(BaseModel):
    id: str
    channel: str
    recipient: str
    status: str
    errorCode: str | None = None
    createdAt: str


class UnsubscribeIn(BaseModel):
    token: str
