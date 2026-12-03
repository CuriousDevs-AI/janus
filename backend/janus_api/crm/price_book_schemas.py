"""Price books, discount limits and quote e-signature requests and responses. Money is a rupee (or
the book's currency) string with two decimals, exact because the server holds paise."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

Price = Decimal
RecordKind = Literal["contact", "deal"]


class EntryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    productId: str = Field(pattern=r"^\d{1,18}$")
    minQty: Decimal = Field(default=Decimal(1), gt=0, le=Decimal("1000000"), decimal_places=3)
    unitPrice: Price = Field(ge=0, le=Decimal("10000000000"), decimal_places=2)
    validFrom: date | None = None
    validTo: date | None = None
    active: bool = True


class PriceBookIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=80)
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    description: str = Field(default="", max_length=1000)
    isDefault: bool = False
    active: bool = True
    validFrom: date | None = None
    validTo: date | None = None
    entries: list[EntryIn] = Field(default_factory=list, max_length=2000)


class EntryOut(BaseModel):
    id: str
    productId: str
    productName: str
    sku: str | None
    catalogPrice: str
    minQty: str
    unitPrice: str
    validFrom: date | None
    validTo: date | None
    active: bool


class PriceBookOut(BaseModel):
    id: str
    name: str
    currency: str
    description: str
    isDefault: bool
    active: bool
    validFrom: date | None
    validTo: date | None
    # Live now: active and today falls within its dates.
    live: bool
    entryCount: int
    customerCount: int
    dealCount: int
    updatedAt: datetime | None = None


class PriceBookDetail(PriceBookOut):
    entries: list[EntryOut]
    links: list["LinkOut"]
    canEdit: bool


class LinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: RecordKind
    recordId: str = Field(pattern=r"^\d{1,18}$")
    # None: take the assignment off.
    priceBookId: str | None = Field(default=None, pattern=r"^\d{1,18}$")


class LinkOut(BaseModel):
    kind: RecordKind
    recordId: str
    label: str
    priceBookId: str
    priceBookName: str


class AppliesOut(BaseModel):
    """Which book prices a deal's quotes, and why."""

    # The deal's customer (contact), to give them a book from the quote.
    contactId: str | None
    dealBook: LinkOut | None
    customerBook: LinkOut | None
    defaultBookId: str | None
    defaultBookName: str | None
    effectiveBookId: str | None
    effectiveBookName: str | None
    source: Literal["deal", "customer", "default", "none"]
    canAssign: bool


class CustomerBookOut(BaseModel):
    """A customer's own price book, and which book prices their deals by default."""

    contactId: str
    customerBook: LinkOut | None
    defaultBookId: str | None
    defaultBookName: str | None
    effectiveBookId: str | None
    effectiveBookName: str | None
    source: Literal["customer", "default", "none"]
    canAssign: bool


class PriceOut(BaseModel):
    """The price a new quote line takes for a product and quantity."""

    productId: str
    quantity: str
    unitPrice: str
    listPrice: str | None
    catalogPrice: str
    priceBookId: str | None
    priceBookName: str | None
    source: Literal["deal", "customer", "default", "catalogue"]
    minQty: str | None
    note: str | None


class LimitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(min_length=1, max_length=80)
    # None: the role follows the company-wide limit.
    maxPct: Decimal | None = Field(default=None, ge=0, le=100, decimal_places=2)


class LimitsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limits: list[LimitIn] = Field(max_length=100)


class LimitOut(BaseModel):
    role: str
    label: str
    maxPct: str | None
    canApprove: bool


class LimitsOut(BaseModel):
    companyPct: str | None
    limits: list[LimitOut]
    canEdit: bool


# E-signature ---------------------------------------------------------------------------------


class SignStartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    version: int = Field(ge=1)


class SignStartOut(BaseModel):
    sentTo: str
    expiresAt: datetime
    # Shown when email is not set up on this server: the code went to the server's log only.
    devNote: str | None = None


class SignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    code: str = Field(pattern=r"^\d{6}$")
    # A PNG drawn on the page, as a data URL.
    signature: str = Field(min_length=100, max_length=400_000)
    agree: Literal[True]
    version: int = Field(ge=1)


class CountersignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="", max_length=120)
    signature: str = Field(min_length=100, max_length=400_000)
    agree: Literal[True]


class SignatureOut(BaseModel):
    party: Literal["customer", "company"]
    name: str
    email: str | None
    title: str | None
    signedAt: datetime
    otpVerifiedAt: datetime | None
    ip: str | None
    userAgent: str | None
    pdfSha256: str


class Check(BaseModel):
    ok: bool
    message: str


class EsignOut(BaseModel):
    version: int
    originalPdfSha256: str
    signedPdfSha256: str | None
    signatures: list[SignatureOut]
    # Recomputed now from the stored files: a change to either shows here.
    originalCheck: Check
    signedCheck: Check
    canCountersign: bool
    kind: str


class EsignSummary(BaseModel):
    """What the quote page needs: the signed version, if any, and the Aadhaar eSign state."""

    signed: EsignOut | None
    aadhaar: Check


PriceBookDetail.model_rebuild()
