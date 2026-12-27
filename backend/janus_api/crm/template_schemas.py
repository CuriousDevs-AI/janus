"""Pydantic schemas for omnichannel template management."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Channel = Literal["email", "whatsapp", "instagram"]
TemplateStatus = Literal[
    "draft",
    "active",
    "ready",
    "submitted",
    "pending_review",
    "approved",
    "rejected",
    "paused",
    "disabled",
    "archived",
]

WHATSAPP_CATEGORIES = ("marketing", "utility", "authentication")
EMAIL_CATEGORIES = (
    "follow_up",
    "introduction",
    "proposal",
    "thank_you",
    "reminder",
    "welcome",
    "onboarding",
    "invoice",
    "meeting",
    "support",
    "general",
)
INSTAGRAM_CATEGORIES = ("quick_reply", "greeting", "follow_up", "general")

SUPPORTED_LANGUAGES = {
    "en": "English",
    "en_US": "English (US)",
    "en_GB": "English (UK)",
    "hi": "Hindi",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "pt_BR": "Portuguese (BR)",
    "ar": "Arabic",
    "zh_CN": "Chinese (Simplified)",
    "ja": "Japanese",
    "ko": "Korean",
    "it": "Italian",
    "nl": "Dutch",
    "ru": "Russian",
    "tr": "Turkish",
    "id": "Indonesian",
    "ms": "Malay",
    "th": "Thai",
    "vi": "Vietnamese",
    "pl": "Polish",
    "uk": "Ukrainian",
    "ta": "Tamil",
    "te": "Telugu",
    "bn": "Bengali",
    "mr": "Marathi",
    "gu": "Gujarati",
    "kn": "Kannada",
    "ml": "Malayalam",
    "pa": "Punjabi",
}

CRM_VARIABLES = [
    {"key": "contact.first_name", "label": "First Name", "group": "Contact"},
    {"key": "contact.last_name", "label": "Last Name", "group": "Contact"},
    {"key": "contact.full_name", "label": "Full Name", "group": "Contact"},
    {"key": "contact.email", "label": "Email", "group": "Contact"},
    {"key": "contact.phone", "label": "Phone", "group": "Contact"},
    {"key": "contact.company", "label": "Company", "group": "Contact"},
    {"key": "company.name", "label": "Company Name", "group": "Company"},
    {"key": "deal.name", "label": "Deal Name", "group": "Deal"},
    {"key": "deal.value", "label": "Deal Value", "group": "Deal"},
    {"key": "deal.expected_close", "label": "Expected Close Date", "group": "Deal"},
    {"key": "deal.stage", "label": "Deal Stage", "group": "Deal"},
    {"key": "lead.stage", "label": "Lead Stage", "group": "Lead"},
    {"key": "lead.source", "label": "Lead Source", "group": "Lead"},
    {"key": "owner.name", "label": "Owner Name", "group": "Team"},
    {"key": "owner.email", "label": "Owner Email", "group": "Team"},
    {"key": "owner.phone", "label": "Owner Phone", "group": "Team"},
]


# --- WhatsApp component schemas ---


class WhatsAppButton(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["quick_reply", "url", "phone_number"]
    text: str = Field(max_length=25)
    url: str = Field(default="", max_length=2000)
    phone_number: str = Field(default="", max_length=20)


class WhatsAppHeader(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["none", "text", "image", "video", "document"] = "none"
    text: str = Field(default="", max_length=60)


class WhatsAppComponents(BaseModel):
    model_config = ConfigDict(extra="forbid")
    header: WhatsAppHeader = Field(default_factory=WhatsAppHeader)
    body: str = Field(default="", max_length=1024)
    footer: str = Field(default="", max_length=60)
    buttons: list[WhatsAppButton] = Field(default_factory=list, max_length=10)


# --- Create/Update schemas ---


class TemplateCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    channel: Channel
    category: str | None = Field(default=None, max_length=50)
    language: str = Field(default="en", max_length=20)
    description: str = Field(default="", max_length=1000)
    tags: list[str] = Field(default_factory=list)
    folder: str | None = Field(default=None, max_length=100)
    # Email fields
    subject: str = Field(default="", max_length=500)
    preheader: str = Field(default="", max_length=250)
    senderName: str = Field(default="", max_length=200)
    senderEmail: str = Field(default="", max_length=200)
    replyTo: str = Field(default="", max_length=200)
    bodyHtml: str = Field(default="", max_length=100_000)
    bodyText: str = Field(default="", max_length=50_000)
    # WhatsApp fields
    components: WhatsAppComponents | None = None
    # Shared
    variables: list[str] = Field(default_factory=list)
    status: TemplateStatus = "draft"


class TemplateUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    category: str | None = None
    language: str | None = Field(default=None, max_length=20)
    description: str | None = Field(default=None, max_length=1000)
    tags: list[str] | None = None
    folder: str | None = None
    subject: str | None = Field(default=None, max_length=500)
    preheader: str | None = Field(default=None, max_length=250)
    senderName: str | None = Field(default=None, max_length=200)
    senderEmail: str | None = Field(default=None, max_length=200)
    replyTo: str | None = Field(default=None, max_length=200)
    bodyHtml: str | None = Field(default=None, max_length=100_000)
    bodyText: str | None = Field(default=None, max_length=50_000)
    components: WhatsAppComponents | None = None
    variables: list[str] | None = None
    status: TemplateStatus | None = None


# --- Output schemas ---


class TemplateOut(BaseModel):
    id: str
    name: str
    channel: Channel
    category: str | None
    language: str
    description: str
    status: TemplateStatus
    subject: str
    preheader: str
    senderName: str
    senderEmail: str
    replyTo: str
    bodyHtml: str
    bodyText: str
    components: dict[str, Any] | None
    variables: list[str]
    tags: list[str]
    folder: str | None
    providerTemplateId: str | None
    providerStatus: str | None
    rejectionReason: str | None
    submittedAt: datetime | None
    approvedAt: datetime | None
    qualityRating: str | None
    version: int
    usageCount: int
    createdBy: str
    updatedBy: str | None
    createdAt: datetime
    updatedAt: datetime
    archivedAt: datetime | None


class TemplateSummary(BaseModel):
    total: int
    active: int
    draft: int
    pendingApproval: int
    rejected: int
    archived: int
    byChannel: dict[str, int]


class TemplateVersionOut(BaseModel):
    id: str
    version: int
    changedBy: str
    createdAt: datetime
    snapshot: dict[str, Any]


class TemplateValidationResult(BaseModel):
    valid: bool
    errors: list[str]
    warnings: list[str]
