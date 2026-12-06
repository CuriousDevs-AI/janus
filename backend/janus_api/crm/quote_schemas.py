"""Quote requests and responses. Money is sent and returned as rupee strings with two decimals
("1810.20"), exact because the server holds paise."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from janus_api.core.gst import GstSlab
from janus_api.core.ids import IdText
from janus_api.crm.schemas import Hsn

QuoteStatus = Literal["draft", "sent", "accepted", "rejected", "expired", "cancelled"]
SupplyType = Literal[
    "b2b", "b2c", "sez_with_tax", "sez_lut", "export_with_tax", "export_lut", "deemed_export"
]
Gstin = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_upper=True, pattern=r"^\d{2}[A-Z0-9]{10}[A-Z0-9]Z[A-Z0-9]$"
    ),
]
Money = Annotated[Decimal, Field(ge=0, le=Decimal("10000000000"), decimal_places=2)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)]


class PartyIn(BaseModel):
    """Bill-to or ship-to, as it should print."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=160)
    company: str = Field(default="", max_length=200)
    address: str = Field(default="", max_length=400)
    city: str = Field(default="", max_length=80)
    state: str = Field(default="", max_length=60)
    pin: str = Field(default="", pattern=r"^(\d{6})?$")
    gstin: Gstin | Literal[""] = ""
    email: str = Field(default="", max_length=320)
    phone: str = Field(default="", max_length=20)


class PartyOut(BaseModel):
    name: str = ""
    company: str = ""
    address: str = ""
    city: str = ""
    state: str = ""
    stateCode: str | None = None
    pin: str = ""
    gstin: str = ""
    email: str = ""
    phone: str = ""


class QuoteLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["item", "charge"] = "item"
    productId: IdText | None = None
    description: str = Field(min_length=1, max_length=500)
    details: str = Field(default="", max_length=2000)
    hsn: Hsn | None = None
    unit: str | None = Field(default=None, max_length=10)
    quantity: Decimal = Field(gt=0, le=Decimal("1000000"), decimal_places=3)
    unitPrice: Money
    discountKind: Literal["pct", "amount"] = "pct"
    discountValue: Decimal = Field(
        default=Decimal(0), ge=0, le=Decimal("10000000000"), decimal_places=2
    )
    gstRate: GstSlab


class QuoteCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    validUntil: date | None = None
    notes: str = Field(default="", max_length=5000)
    # Within the seller's state (CGST + SGST) or not (IGST). Needed only when Janus cannot tell
    # from the company's GSTIN and the customer's GSTIN or state.
    sameState: bool | None = None
    supplyType: SupplyType | None = None


class QuoteUpdateIn(BaseModel):
    """A draft's header and lines in one call; `lockVersion` must match (someone else may have
    saved in between)."""

    model_config = ConfigDict(extra="forbid")
    lockVersion: int
    title: str = Field(default="", max_length=200)
    validUntil: date | None = None
    notes: Text = ""
    terms: Text = ""
    paymentTerms: Text = ""
    deliveryTerms: Text = ""
    supplyType: SupplyType = "b2b"
    posStateCode: str | None = Field(default=None, pattern=r"^\d{2}$")
    sameState: bool | None = None
    billTo: PartyIn
    shipTo: PartyIn | None = None
    quoteDiscount: Money = Decimal(0)
    lines: list[QuoteLineIn] = Field(min_length=1, max_length=100)


class QuoteStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["sent", "accepted", "rejected"]
    # How the customer said yes or no when it is recorded by hand (WhatsApp, phone, signed copy).
    note: str = Field(default="", max_length=1000)


class QuoteReviseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    notes: str | None = Field(default=None, max_length=5000)
    validUntil: date | None = None


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(default="", max_length=1000)


class ReasonIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=3, max_length=500)


class HsnFixIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hsn: Hsn


class RemindersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paused: bool


class QuoteLineOut(BaseModel):
    id: str
    position: int
    kind: str
    productId: str | None = None
    description: str
    details: str = ""
    hsn: str | None = None
    unit: str | None = None
    quantity: str
    unitPrice: str
    discountKind: str
    discountValue: str
    gstRate: str
    gross: str
    discount: str
    taxable: str
    cgst: str
    sgst: str
    igst: str
    # Older readers: the line's taxable value and rate.
    lineTotal: str
    taxPct: str
    # The price book's price the line is measured against (selling below it is a discount).
    listPrice: str | None = None
    priceBookId: str | None = None


class RateRowOut(BaseModel):
    rate: str
    taxable: str
    cgst: str
    sgst: str
    igst: str


class ApprovalOut(BaseModel):
    state: str
    limitPct: str | None = None
    requestedByName: str | None = None
    requestedAt: datetime | None = None
    decidedByName: str | None = None
    decidedAt: datetime | None = None
    note: str | None = None


class Blocker(BaseModel):
    code: str
    message: str


class QuoteOut(BaseModel):
    id: str
    dealId: str
    number: str
    version: int = 1
    status: str
    title: str = ""
    validUntil: date | None
    issuedOn: date | None = None
    notes: str
    terms: str = ""
    paymentTerms: str = ""
    deliveryTerms: str = ""
    sameState: bool | None = None
    supplyType: str = "b2b"
    posStateCode: str | None = None
    posLabel: str | None = None
    gstBasis: str = ""
    billTo: PartyOut = PartyOut()
    shipTo: PartyOut | None = None
    gross: str = "0.00"
    quoteDiscount: str = "0.00"
    discount: str = "0.00"
    taxable: str = "0.00"
    cgst: str = "0.00"
    sgst: str = "0.00"
    igst: str = "0.00"
    total: str
    taxSummary: list[RateRowOut] = []
    maxDiscountPct: str = "0.00"
    blendedDiscountPct: str = "0.00"
    approval: ApprovalOut = ApprovalOut(state="not_needed")
    dealName: str | None = None
    dealStage: str | None = None
    customerName: str | None = None
    customerCompany: str | None = None
    ownerId: str | None = None
    ownerName: str | None = None
    sentAt: datetime | None = None
    sentChannel: str | None = None
    delivery: str | None = None
    viewCount: int = 0
    firstViewedAt: datetime | None = None
    lastViewedAt: datetime | None = None
    acceptedAt: datetime | None = None
    acceptedVia: str | None = None
    acceptedByName: str | None = None
    acceptanceIp: str | None = None
    acceptedVersion: int | None = None
    declinedAt: datetime | None = None
    declineReason: str | None = None
    cancelledAt: datetime | None = None
    cancelReason: str | None = None
    expiredAt: datetime | None = None
    remindersPaused: bool = False
    remindersSent: int = 0
    invoiceId: str | None = None
    invoiceNumber: str | None = None
    createdBy: str | None
    createdByName: str | None = None
    items: list[QuoteLineOut] = []
    lockVersion: int = 1
    allowedActions: list[str] = []
    blockers: list[Blocker] = []
    createdAt: datetime
    updatedAt: datetime | None = None


class QuotePage(BaseModel):
    items: list[QuoteOut]
    total: int
    nextCursor: str | None = None


class QuoteSummary(BaseModel):
    openCount: int
    openValue: str
    acceptedThisMonthCount: int
    acceptedThisMonthValue: str
    winRatePct: int | None
    avgDaysToAccept: float | None
    awaitingMyApproval: int
    expiringSoon: int


class QuoteSetup(BaseModel):
    """What a new quote for this deal will use: whether GST is within one state, and why."""

    sameState: bool | None
    sellerGstin: str | None
    sellerState: str | None
    buyerGstin: str | None
    buyerState: str | None
    missingHsn: int
    items: int


class QuoteVersionOut(BaseModel):
    id: str
    quoteId: str
    version: int
    sent: bool
    sha256: str | None = None
    issuedOn: date | None = None
    sentAt: datetime | None = None
    total: str | None = None
    lines: int = 0
    status: str | None = None
    createdBy: str | None
    createdAt: datetime
    snapshot: dict[str, object] = {}


class QuoteEventOut(BaseModel):
    id: str
    version: int
    kind: str
    channel: str | None = None
    actorName: str | None = None
    ip: str | None = None
    details: dict[str, Any] = {}
    delivery: str | None = None
    at: datetime


class DocumentOut(BaseModel):
    """The document as it prints: frozen when that version was sent, else a live draft."""

    frozen: bool
    version: int
    sha256: str | None = None
    document: dict[str, Any]


class SendIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Literal["email", "whatsapp", "manual"]
    numberId: IdText | None = None
    subject: str = Field(default="", max_length=300)
    message: str = Field(default="", max_length=4000)
    templateName: str | None = Field(default=None, max_length=512)
    language: str | None = Field(default=None, max_length=20)
    parameters: list[str] = Field(default_factory=list, max_length=20)
    note: str = Field(default="", max_length=500)


class SendChannel(BaseModel):
    numberId: str
    channel: str
    label: str
    ready: bool
    windowOpen: bool = False
    templates: list[dict[str, Any]] = []
    problem: str | None = None


class SendOptions(BaseModel):
    contactName: str
    email: str | None
    phone: str | None
    whatsappOptIn: bool
    doNotContact: bool
    channels: list[SendChannel]
    filename: str
    link: str | None
    subject: str
    message: str
    whatsappText: str
    blockers: list[Blocker] = []


class SendOut(BaseModel):
    quote: QuoteOut
    link: str
    messageId: str | None = None
    conversationId: str | None = None
    whatsappUrl: str | None = None


class QuoteSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prefix: str = Field(default="QT", min_length=1, max_length=10, pattern=r"^[A-Za-z0-9]+$")
    fySeries: bool = True
    defaultValidityDays: int = Field(default=15, ge=1, le=365)
    defaultTerms: Text = ""
    defaultPaymentTerms: Text = ""
    defaultDeliveryTerms: Text = ""
    approvalAbovePct: Decimal | None = Field(default=None, ge=0, lt=100, decimal_places=2)
    bankName: str = Field(default="", max_length=120)
    bankAccountName: str = Field(default="", max_length=160)
    bankAccountNumber: str = Field(default="", pattern=r"^(\d{6,18})?$")
    bankIfsc: str = Field(default="", pattern=r"^([A-Z]{4}0[A-Z0-9]{6})?$")
    bankBranch: str = Field(default="", max_length=120)
    upiId: str = Field(default="", pattern=r"^([A-Za-z0-9._-]{2,64}@[A-Za-z]{2,20})?$")
    signatoryName: str = Field(default="", max_length=120)
    signatoryTitle: str = Field(default="", max_length=120)
    remindersOn: bool = True
    remindDaysBefore: int = Field(default=3, ge=1, le=30)


class QuoteSettingsOut(BaseModel):
    prefix: str
    fySeries: bool
    defaultValidityDays: int
    defaultTerms: str
    defaultPaymentTerms: str
    defaultDeliveryTerms: str
    approvalAbovePct: str | None
    bankName: str
    bankAccountName: str
    # Masked: the full number prints only on the document.
    bankAccountNumber: str
    bankAccountMasked: str
    bankIfsc: str
    bankBranch: str
    upiId: str
    signatoryName: str
    signatoryTitle: str
    remindersOn: bool
    remindDaysBefore: int
    nextNumber: str
    canEdit: bool


class GstRatesOut(BaseModel):
    rates: list[str]
    current: list[str]
    check: list[str]
    supplyTypes: dict[str, str]
    states: dict[str, str]


class PublicAcceptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=120)
    contact: str = Field(default="", max_length=320)
    agree: Literal[True]
    version: int = Field(ge=1)


class PublicDeclineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=3, max_length=500)
    version: int = Field(ge=1)


class PublicQuoteOut(BaseModel):
    company: str
    number: str
    version: int
    status: str
    validUntil: date | None
    total: str
    canRespond: bool
    expired: bool
    respondedAt: datetime | None = None
    respondedBy: str | None = None
    declineReason: str | None = None
    sellerEmail: str | None = None
    sellerPhone: str | None = None
    sha256: str | None = None
    document: dict[str, Any]
    # Electronic signature (typed name, drawn signature, email code) on this version.
    canSign: bool = False
    signed: bool = False
    signedBy: str | None = None
    signedAt: datetime | None = None
    countersigned: bool = False
