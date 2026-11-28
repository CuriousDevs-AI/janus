"""Pydantic schemas for channel management API."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ChannelConnectionIn(BaseModel):
    channel: str = Field(max_length=20)
    provider: str = Field(max_length=30)
    name: str = Field(max_length=200)
    # WhatsApp
    wabaId: str | None = Field(default=None, max_length=40)
    phoneNumberId: str | None = Field(default=None, max_length=40)
    displayPhone: str | None = Field(default=None, max_length=80)
    verifiedName: str | None = Field(default=None, max_length=200)
    accessToken: str | None = Field(default=None, max_length=2000)
    appSecret: str | None = Field(default=None, max_length=500)
    connectionMode: str | None = Field(default=None, max_length=20)
    # Email
    sendingDomain: str | None = Field(default=None, max_length=255)
    senderEmail: str | None = Field(default=None, max_length=255)
    senderName: str | None = Field(default=None, max_length=200)
    smtpConfig: dict | None = None


class ChannelConnectionOut(BaseModel):
    id: str
    channel: str
    provider: str
    name: str
    status: str
    wabaId: str | None = None
    phoneNumberId: str | None = None
    displayPhone: str | None = None
    verifiedName: str | None = None
    connectionMode: str | None = None
    phoneQuality: str | None = None
    messagingLimit: str | None = None
    sendingDomain: str | None = None
    senderEmail: str | None = None
    senderName: str | None = None
    spfVerified: bool = False
    dkimVerified: bool = False
    dmarcVerified: bool = False
    webhookVerifiedAt: str | None = None
    createdAt: str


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
