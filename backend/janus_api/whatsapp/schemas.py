from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
    model_validator,
)

from janus_api.auth.schemas import Identifier

MetaId = Annotated[str, StringConstraints(pattern=r"^[0-9]{5,40}$")]


class ConnectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wabaId: MetaId
    phoneNumberId: MetaId
    accessToken: SecretStr = Field(min_length=20, max_length=4096)
    appSecret: SecretStr = Field(min_length=16, max_length=256)
    label: str | None = Field(default=None, max_length=80, pattern=r"^[^\x00]*$")


class ConnectionOut(BaseModel):
    """One WhatsApp number. `id` is used everywhere a number is chosen (numberId)."""

    id: str
    label: str = ""
    channel: str = "whatsapp"
    provider: str = "meta"
    providerLabel: str = ""
    isDefault: bool = False
    capabilities: list[str] = Field(default_factory=list)
    # "not_routed": Meta says this number's replies go to another provider (error 131070).
    routingStatus: str | None = None
    qualityRating: str | None = None
    messagingLimit: str | None = None
    healthCheckedAt: datetime | None = None
    wabaId: str
    phoneNumberId: str
    displayPhone: str
    verifiedName: str
    status: str
    callbackUrl: str
    webhookVerifiedAt: datetime | None
    verifyToken: str | None = None
    # A provider number: whether Janus set its own webhook there (else paste callbackUrl).
    webhookRegistered: bool | None = None
    # What someone must do about this number, in plain words ("" when nothing).
    attention: str = ""
    # A number that stays on the phone: asking | importing | done | off | late, and percent done.
    pastChats: str | None = None
    pastChatsProgress: int | None = None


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
    # Which of the company's numbers to write from; the default number when left out.
    numberId: Identifier | None = None


class StartConversation(BaseModel):
    """A chat with someone who is not a lead yet: a mobile number (or an email for an inbox)."""

    model_config = ConfigDict(extra="forbid")
    numberId: Identifier | None = None
    phone: str = Field(default="", max_length=32)
    email: EmailStr | None = None
    name: str = Field(default="", max_length=160)
    # The CRM workspace for a new lead; the number's own workspace when left out.
    crmId: Identifier | None = None
    requirement: str = Field(default="", max_length=1000)


MEDIA_KINDS = ("image", "video", "audio", "document")


class SendMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[
        "text", "template", "image", "video", "audio", "document", "email", "contact_request"
    ]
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
    # Email only: the subject line ("Re: …" of the customer's mail when left empty).
    subject: str = Field(default="", max_length=500, pattern=r"^[^\x00\r\n]*$")

    @model_validator(mode="after")
    def valid_message(self) -> Self:
        if self.kind == "email":
            if (not self.body.strip() and not self.mediaId) or self.templateName or self.parameters:
                raise ValueError("Write the email or attach a file")
            return self
        if self.subject:
            raise ValueError("Only emails have a subject")
        if self.kind in ("text", "contact_request"):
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
    # None as well where the asker's field access hides it (service.as_read).
    phone: str | None = None
    company: str
    ownerId: str | None = None
    ownerName: str | None = None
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
    # Messenger / Instagram with Meta's Human Agent approval: a person may still reply until.
    extendedWindowEndsAt: datetime | None = None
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
    numberId: str | None = None
    numberLabel: str | None = None
    channel: str = "whatsapp"
    email: str | None = None
    # WhatsApp: their username, whether they have not shared their number with us, and whether
    # Janus can send them the button that asks for it.
    username: str | None = None
    numberNotShared: bool = False
    canAskNumber: bool = False
    subject: str | None = None
    members: list[MemberOut] = Field(default_factory=list)


class StartedConversation(BaseModel):
    chat: ConversationOut
    leadCreated: bool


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
    subject: str | None = None
    # Sent or written by a workflow: its name ("Automatic reply · Welcome").
    automation: str | None = None


class UsageOut(BaseModel):
    serviceThisMonth: int
    templatesThisMonth: int
    freeServicePerMonth: int


class NumberUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str | None = Field(default=None, max_length=80, pattern=r"^[^\x00]*$")
    isDefault: bool | None = None


ProviderName = Literal["360dialog", "gupshup", "wati", "doubletick", "aisensy", "interakt"]


class ProviderConnectInput(BaseModel):
    """A number already on a provider. Which fields matter depends on the provider; the API
    key is kept encrypted and never shown again."""

    model_config = ConfigDict(extra="forbid")
    provider: ProviderName
    label: str = Field(default="", max_length=80, pattern=r"^[^\x00]*$")
    apiKey: SecretStr = Field(min_length=8, max_length=4096)
    phone: str = Field(min_length=8, max_length=20, pattern=r"^\+?[0-9 ]+$")
    appId: str = Field(default="", max_length=120, pattern=r"^[A-Za-z0-9_.:-]*$")
    apiHost: str = Field(default="", max_length=200)
    # The signing secret from the provider's dashboard (AiSensy). Janus makes one when empty.
    webhookSecret: SecretStr | None = Field(default=None, max_length=256)


class EmbeddedSignupConfig(BaseModel):
    enabled: bool
    appId: str = ""
    configId: str = ""
    graphVersion: str = ""
    # Meta's limits, said plainly before anyone starts (Embedded Signup → Onboarding as a Tech
    # Provider; Business phone numbers).
    limits: list[str] = Field(default_factory=list)


class EmbeddedSignupInput(BaseModel):
    """What Meta's popup returns: the code, and from its session message the account ids."""

    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=10, max_length=2048, pattern=r"^[A-Za-z0-9_.#-]+$")
    wabaId: MetaId
    # Meta's event for a number that stays on the phone names only the account; Janus then asks
    # Meta which number it is.
    phoneNumberId: MetaId | None = None
    # The business keeps using the WhatsApp Business app on this number (coexistence): from
    # Meta's session event FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING.
    coexistence: bool = False
    businessId: str | None = Field(default=None, pattern=r"^[0-9]{1,40}$")
    label: str = Field(default="", max_length=80, pattern=r"^[^\x00]*$")


class MailboxInput(BaseModel):
    """A mailbox that sends through its own mail server and receives forwarded mail."""

    model_config = ConfigDict(extra="forbid")
    label: str = Field(default="", max_length=80, pattern=r"^[^\x00]*$")
    address: EmailStr
    fromName: str = Field(default="", max_length=120, pattern=r"^[^\x00\r\n]*$")
    smtpHost: str = Field(min_length=3, max_length=200, pattern=r"^[A-Za-z0-9.-]+$")
    smtpPort: int = Field(default=587)
    smtpSecurity: Literal["starttls", "ssl"] = "starttls"
    smtpUsername: str = Field(default="", max_length=254)
    smtpPassword: SecretStr = Field(min_length=1, max_length=1024)


class AiText(BaseModel):
    text: str
