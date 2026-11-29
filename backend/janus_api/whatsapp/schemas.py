from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator

from janus_api.auth.schemas import Identifier

MetaId = Annotated[str, StringConstraints(pattern=r"^[0-9]{5,40}$")]


class ConnectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wabaId: MetaId
    phoneNumberId: MetaId
    accessToken: SecretStr = Field(min_length=20, max_length=4096)
    appSecret: SecretStr = Field(min_length=16, max_length=256)


class ConnectionOut(BaseModel):
    id: str
    wabaId: str
    phoneNumberId: str
    displayPhone: str
    verifiedName: str
    status: str
    callbackUrl: str
    webhookVerifiedAt: datetime | None
    verifyToken: str | None = None


class TemplateOut(BaseModel):
    name: str
    language: str
    body: str
    header: str = ""
    footer: str = ""
    parameterCount: int


class OpenConversation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contactId: Identifier


MEDIA_KINDS = ("image", "video", "audio", "document")


class SendMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["text", "template", "image", "video", "audio", "document"]
    body: str = Field(default="", max_length=4096, pattern=r"^[^\x00]*$")
    templateName: str = Field(default="", max_length=512, pattern=r"^[a-z0-9_]*$")
    language: str = Field(default="", max_length=20, pattern=r"^[A-Za-z_]*$")
    parameters: list[
        Annotated[str, StringConstraints(min_length=1, max_length=1024, pattern=r"^[^\x00]*$")]
    ] = Field(default_factory=list, max_length=20)
    optInConfirmed: bool = False
    # A file uploaded first with POST …/media; body is its caption.
    mediaId: Identifier | None = None
    # The message this one answers (shown quoted on the customer's phone).
    replyToId: Identifier | None = None

    @model_validator(mode="after")
    def valid_message(self) -> Self:
        if self.kind == "text":
            if (
                not self.body.strip()
                or self.templateName
                or self.language
                or self.parameters
                or self.mediaId
            ):
                raise ValueError("Provide a text message only")
        elif self.kind in MEDIA_KINDS:
            if not self.mediaId or self.templateName or self.parameters:
                raise ValueError("Attach a file to send")
            if len(self.body) > 1024 or (self.kind == "audio" and self.body):
                raise ValueError("Captions are up to 1,024 characters; voice notes have none")
        elif (
            self.body
            or not self.templateName
            or not self.language
            or not self.optInConfirmed
            or self.mediaId
        ):
            raise ValueError("Select a template and confirm WhatsApp opt-in")
        return self


class MediaOut(BaseModel):
    id: str
    kind: Literal["image", "video", "audio", "document", "sticker"]
    mimeType: str
    filename: str
    sizeBytes: int | None
    status: Literal["pending", "stored", "failed"]
    errorCode: str | None = None


class QuotedOut(BaseModel):
    id: str
    direction: str
    body: str
    kind: str


class ReactInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Empty takes the reaction back.
    emoji: str = Field(default="", max_length=16, pattern=r"^[^\x00\s]*$")


class TagOut(BaseModel):
    id: str
    name: str
    color: str


class MemberOut(BaseModel):
    userId: str
    name: str
    addedBy: str | None
    createdAt: datetime


class ConversationOut(BaseModel):
    id: str
    contactId: str
    name: str
    phone: str | None
    company: str
    ownerId: str | None
    ownerName: str | None
    status: str
    assignedUserId: str | None
    assignedUserName: str | None
    unreadCount: int
    priority: str
    lastMessageBody: str | None
    whatsappOptIn: bool
    doNotContact: bool
    consentSource: str | None
    consentUpdatedAt: datetime | None
    lastMessageAt: datetime
    lastInboundAt: datetime | None
    replyWindowEndsAt: datetime | None
    tags: list[TagOut]
    leadId: str | None = None
    leadStage: str | None = None
    crmId: str | None = None
    crmName: str | None = None
    snoozedUntil: datetime | None = None
    closedReason: str | None = None
    optedOut: bool = False
    assignedAt: datetime | None = None
    awaitingSince: datetime | None = None
    slaDueAt: datetime | None = None
    members: list[MemberOut] = Field(default_factory=list)


class ViewCounts(BaseModel):
    overdue: int = 0
    mine: int
    unassigned: int
    collaborating: int
    mentions: int
    snoozed: int
    closed: int
    all: int


class NoteOut(BaseModel):
    id: str
    userId: str
    userName: str
    body: str
    createdAt: datetime


class QuickReplyOut(BaseModel):
    id: str
    title: str
    body: str
    shared: bool
    createdAt: datetime
    mine: bool = True


class AssignInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    userId: Identifier | None = None


CloseReason = Literal[
    "resolved", "deal_won", "deal_lost", "no_response", "spam", "duplicate", "other"
]


class StatusInput(BaseModel):
    """Open, Pending (waiting on the customer), Snoozed until a time, or Closed with a reason.
    "resolved" is still accepted from older screens and means Closed (resolved)."""

    model_config = ConfigDict(extra="forbid")
    status: Literal["open", "pending", "snoozed", "closed", "resolved"]
    snoozeUntil: datetime | None = None
    reason: CloseReason | None = None
    note: str = Field(default="", max_length=500, pattern=r"^[^\x00]*$")


class MemberInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    userId: Identifier


class AgentStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["available", "busy", "away"]
    maxOpen: int = Field(default=0, ge=0, le=500)


class AgentStatusOut(BaseModel):
    status: Literal["available", "busy", "away"]
    maxOpen: int
    openChats: int


class AgentOut(BaseModel):
    userId: str
    name: str
    status: Literal["available", "busy", "away"]
    openChats: int
    maxOpen: int


class AssignRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keyword: str = Field(min_length=1, max_length=60, pattern=r"^[^\x00]*$")
    userId: Identifier


class RoutingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slaFirstMinutes: int | None = Field(default=None, ge=1, le=10080)
    slaNextMinutes: int | None = Field(default=None, ge=1, le=10080)
    reassignMinutes: int | None = Field(default=None, ge=1, le=1440)
    crmId: Identifier | None = None
    closedLeadRule: Literal["new", "reopen"] = "new"
    fallbackUserId: Identifier | None = None
    rules: list[AssignRule] = Field(default_factory=list, max_length=50)


class RoutingOut(BaseModel):
    slaFirstMinutes: int | None = None
    slaNextMinutes: int | None = None
    reassignMinutes: int | None = None
    crmId: str | None
    crmName: str | None
    closedLeadRule: Literal["new", "reopen"]
    fallbackUserId: str | None
    rules: list[dict[str, str]]


class ChatEventOut(BaseModel):
    id: str
    conversationId: str
    kind: str


class ChatFeedOut(BaseModel):
    cursor: str
    events: list[ChatEventOut]


class PriorityInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    priority: Literal["normal", "high", "urgent"]


class NoteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: str = Field(min_length=1, max_length=4000, pattern=r"^[^\x00]*$")
    # Teammates @mentioned: each becomes a collaborator and is notified.
    mentions: list[Identifier] = Field(default_factory=list, max_length=20)


class TagInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=50, pattern=r"^[^\x00]*$")
    color: str = Field(default="gray", max_length=20, pattern=r"^[a-z]+$|^#[0-9a-fA-F]{6}$")


class QuickReplyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00]*$")
    body: str = Field(min_length=1, max_length=4096, pattern=r"^[^\x00]*$")
    shared: bool = False


class MessageOut(BaseModel):
    id: str
    # inbound / outbound go to or come from the customer; note and system only the team sees.
    direction: str
    kind: str
    body: str
    status: str
    errorCode: str | None
    createdAt: datetime
    senderId: str | None = None
    senderName: str | None = None
    event: str | None = None
    mentions: list[str] = Field(default_factory=list)
    media: MediaOut | None = None
    replyTo: QuotedOut | None = None
    reactions: dict[str, str] = Field(default_factory=dict)
    # 'phone' when typed in the WhatsApp Business app on the same number.
    source: str = "janus"


class UsageOut(BaseModel):
    serviceThisMonth: int
    templatesThisMonth: int
    freeServicePerMonth: int
