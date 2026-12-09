/**
 * Quote types and the small helpers every quote screen shares. Money comes from the server as
 * rupee strings with two decimals ("1810.20"), worked out in paise there; the screen only formats
 * it. Previews while typing use the same paise maths as the server (crm/gst.py), and the server's
 * answer replaces them on save.
 */
import { companyDay, formatDate, formatDateTime } from "@/lib/format";

export type QuoteStatus = "draft" | "sent" | "accepted" | "rejected" | "expired" | "cancelled";
export type SupplyType = "b2b" | "b2c" | "sez_with_tax" | "sez_lut" | "export_with_tax" | "export_lut" | "deemed_export";
export type QuoteAction =
  | "edit" | "refresh" | "send" | "mark_sent" | "accept" | "decline" | "cancel" | "revise" | "duplicate"
  | "request_approval" | "approve" | "reject_approval" | "fix_hsn" | "invoice" | "reminders";

export interface QuoteParty {
  name: string;
  company: string;
  address: string;
  city: string;
  state: string;
  stateCode: string | null;
  pin: string;
  gstin: string;
  email: string;
  phone: string;
}

export interface QuoteLine {
  id: string;
  position: number;
  kind: "item" | "charge";
  productId: string | null;
  description: string;
  details: string;
  hsn: string | null;
  unit: string | null;
  quantity: string;
  unitPrice: string;
  discountKind: "pct" | "amount";
  discountValue: string;
  gstRate: string;
  gross: string;
  discount: string;
  taxable: string;
  cgst: string;
  sgst: string;
  igst: string;
  /** The price book's price this line is measured against: selling below it counts as a discount. */
  listPrice?: string | null;
  priceBookId?: string | null;
}

export interface RateRow { rate: string; taxable: string; cgst: string; sgst: string; igst: string }
export interface Blocker { code: string; message: string }

export interface Quote {
  id: string;
  dealId: string;
  number: string;
  version: number;
  status: QuoteStatus;
  title: string;
  validUntil: string | null;
  issuedOn: string | null;
  notes: string;
  terms: string;
  paymentTerms: string;
  deliveryTerms: string;
  sameState: boolean | null;
  supplyType: SupplyType;
  posStateCode: string | null;
  posLabel: string | null;
  gstBasis: string;
  billTo: QuoteParty;
  shipTo: QuoteParty | null;
  gross: string;
  quoteDiscount: string;
  discount: string;
  taxable: string;
  cgst: string;
  sgst: string;
  igst: string;
  total: string;
  taxSummary: RateRow[];
  maxDiscountPct: string;
  blendedDiscountPct: string;
  approval: {
    state: "not_needed" | "required" | "pending" | "approved" | "rejected";
    limitPct: string | null;
    requestedByName: string | null;
    requestedAt: string | null;
    decidedByName: string | null;
    decidedAt: string | null;
    note: string | null;
  };
  dealName: string | null;
  dealStage: string | null;
  customerName: string | null;
  customerCompany: string | null;
  ownerId: string | null;
  ownerName: string | null;
  sentAt: string | null;
  sentChannel: "email" | "whatsapp" | "manual" | null;
  delivery: string | null;
  viewCount: number;
  firstViewedAt: string | null;
  lastViewedAt: string | null;
  acceptedAt: string | null;
  acceptedVia: "link" | "esign" | "manual" | null;
  acceptedByName: string | null;
  acceptanceIp: string | null;
  acceptedVersion: number | null;
  declinedAt: string | null;
  declineReason: string | null;
  cancelledAt: string | null;
  cancelReason: string | null;
  expiredAt: string | null;
  remindersPaused: boolean;
  remindersSent: number;
  invoiceId: string | null;
  invoiceNumber: string | null;
  createdBy: string | null;
  createdByName: string | null;
  items: QuoteLine[];
  lockVersion: number;
  allowedActions: QuoteAction[];
  blockers: Blocker[];
  createdAt: string;
  updatedAt: string | null;
}

export interface QuotePage { items: Quote[]; total: number; nextCursor: string | null }

export interface QuoteSummary {
  openCount: number;
  openValue: string;
  acceptedThisMonthCount: number;
  acceptedThisMonthValue: string;
  winRatePct: number | null;
  avgDaysToAccept: number | null;
  awaitingMyApproval: number;
  expiringSoon: number;
}

export interface QuoteSetup {
  sameState: boolean | null;
  sellerGstin: string | null;
  sellerState: string | null;
  buyerGstin: string | null;
  buyerState: string | null;
  missingHsn: number;
  items: number;
}

export interface QuoteEvent {
  id: string;
  version: number;
  kind: string;
  channel: string | null;
  actorName: string | null;
  ip: string | null;
  details: Record<string, unknown>;
  delivery: string | null;
  at: string;
}

export interface QuoteVersion {
  id: string;
  version: number;
  sent: boolean;
  sha256: string | null;
  issuedOn: string | null;
  sentAt: string | null;
  total: string | null;
  lines: number;
  createdAt: string;
}

export interface SendChannel {
  numberId: string;
  channel: "email" | "whatsapp";
  label: string;
  ready: boolean;
  windowOpen: boolean;
  templates: { name: string; language: string; body: string; parameterCount: number }[];
  problem: string | null;
}

export interface SendOptions {
  contactName: string;
  email: string | null;
  phone: string | null;
  whatsappOptIn: boolean;
  doNotContact: boolean;
  channels: SendChannel[];
  filename: string;
  link: string | null;
  subject: string;
  message: string;
  whatsappText: string;
  blockers: Blocker[];
}

export interface SendResult { quote: Quote; link: string; messageId: string | null; conversationId: string | null; whatsappUrl: string | null }

export interface QuoteSettings {
  prefix: string;
  fySeries: boolean;
  defaultValidityDays: number;
  defaultTerms: string;
  defaultPaymentTerms: string;
  defaultDeliveryTerms: string;
  approvalAbovePct: string | null;
  bankName: string;
  bankAccountName: string;
  bankAccountNumber: string;
  bankAccountMasked: string;
  bankIfsc: string;
  bankBranch: string;
  upiId: string;
  signatoryName: string;
  signatoryTitle: string;
  remindersOn: boolean;
  remindDaysBefore: number;
  nextNumber: string;
  canEdit: boolean;
}

/** The document as it prints (crm/quotes_doc.py build()). */
export interface QuoteDocument {
  kind: "quotation";
  number: string;
  version: number;
  title: string;
  issuedOn: string | null;
  validUntil: string | null;
  supplyType: SupplyType;
  supplyLabel: string;
  pos: { code: string | null; label: string | null };
  mode: "intra" | "inter" | "zero";
  gstBasis: string;
  legend: string | null;
  seller: { name: string; address: string; city: string; state: string; stateCode: string | null; gstin: string; pan: string; email: string; phone: string; logo: string | null };
  billTo: QuoteParty;
  shipTo: QuoteParty | null;
  lines: {
    n: number; kind: "item" | "charge"; description: string; details: string; hsn: string; unit: string; quantity: string;
    unitPrice: string; discount: string; gross: string; discountAmount: string; taxable: string; rate: string; cgst: string; sgst: string; igst: string;
  }[];
  quoteDiscount: string;
  summary: RateRow[];
  totals: { gross: string; discount: string; taxable: string; cgst: string; sgst: string; igst: string; total: string };
  amountInWords: string;
  notes: string;
  terms: string;
  paymentTerms: string;
  deliveryTerms: string;
  bank: { bankName: string; accountName: string; accountNumber: string; ifsc: string; branch: string; upi: string } | null;
  signatory: { company: string; name: string; title: string };
  preparedBy: string;
  supersedes: string | null;
}

export interface DocumentResponse { frozen: boolean; version: number; sha256: string | null; document: QuoteDocument }

export interface PublicQuote {
  company: string;
  number: string;
  version: number;
  status: QuoteStatus | "revising";
  validUntil: string | null;
  total: string;
  canRespond: boolean;
  expired: boolean;
  respondedAt: string | null;
  respondedBy: string | null;
  declineReason: string | null;
  sellerEmail: string | null;
  sellerPhone: string | null;
  sha256: string | null;
  document: QuoteDocument | Record<string, never>;
  canSign: boolean;
  signed: boolean;
  signedBy: string | null;
  signedAt: string | null;
  countersigned: boolean;
}

/* Price books, discount limits by role, and e-signatures. */

export interface PriceBook {
  id: string;
  name: string;
  currency: string;
  description: string;
  isDefault: boolean;
  active: boolean;
  validFrom: string | null;
  validTo: string | null;
  live: boolean;
  entryCount: number;
  customerCount: number;
  dealCount: number;
  updatedAt: string | null;
}

export interface PriceBookEntry {
  id: string;
  productId: string;
  productName: string;
  sku: string | null;
  catalogPrice: string;
  minQty: string;
  unitPrice: string;
  validFrom: string | null;
  validTo: string | null;
  active: boolean;
}

export interface PriceBookLink { kind: "contact" | "deal"; recordId: string; label: string; priceBookId: string; priceBookName: string }

export interface PriceBookDetail extends PriceBook { entries: PriceBookEntry[]; links: PriceBookLink[]; canEdit: boolean }

export interface PriceBookApplies {
  contactId: string | null;
  dealBook: PriceBookLink | null;
  customerBook: PriceBookLink | null;
  defaultBookId: string | null;
  defaultBookName: string | null;
  effectiveBookId: string | null;
  effectiveBookName: string | null;
  source: "deal" | "customer" | "default" | "none";
  canAssign: boolean;
}

export interface LinePrice {
  productId: string;
  quantity: string;
  // Left out for a role that hides Deal value.
  unitPrice?: string;
  listPrice?: string | null;
  catalogPrice?: string;
  priceBookId: string | null;
  priceBookName: string | null;
  source: "deal" | "customer" | "default" | "catalogue";
  minQty: string | null;
  note: string | null;
}

/** A new deal pricing line's price, plus the deal owner's discount limit. */
export interface DealLinePrice extends LinePrice { limitPct?: string | null }

/** A customer's own price book, and which book prices their deals unless a deal has its own. */
export interface CustomerPriceBook {
  contactId: string;
  customerBook: PriceBookLink | null;
  defaultBookId: string | null;
  defaultBookName: string | null;
  effectiveBookId: string | null;
  effectiveBookName: string | null;
  source: "customer" | "default" | "none";
  canAssign: boolean;
}

export interface DiscountLimits {
  companyPct: string | null;
  limits: { role: string; label: string; maxPct: string | null; canApprove: boolean }[];
  canEdit: boolean;
}

export interface SignCheck { ok: boolean; message: string }

export interface QuoteSignature {
  party: "customer" | "company";
  name: string;
  email: string | null;
  title: string | null;
  signedAt: string;
  otpVerifiedAt: string | null;
  ip: string | null;
  userAgent: string | null;
  pdfSha256: string;
}

export interface QuoteEsign {
  signed: {
    version: number;
    originalPdfSha256: string;
    signedPdfSha256: string | null;
    signatures: QuoteSignature[];
    originalCheck: SignCheck;
    signedCheck: SignCheck;
    canCountersign: boolean;
    kind: string;
  } | null;
  aadhaar: SignCheck;
}

export const QUOTE_STATUS: Record<QuoteStatus, { label: string; tone: "neutral" | "info" | "success" | "danger" | "warning" }> = {
  draft: { label: "Draft", tone: "neutral" },
  sent: { label: "Sent", tone: "info" },
  accepted: { label: "Accepted", tone: "success" },
  rejected: { label: "Declined", tone: "danger" },
  expired: { label: "Expired", tone: "warning" },
  cancelled: { label: "Cancelled", tone: "neutral" },
};

/** Every GST rate the server accepts, the 22 Sep 2025 slabs first. */
export const GST_RATES = ["0", "5", "18", "40", "0.1", "0.25", "1.5", "3", "6", "12", "28"] as const;
/** Still valid for a few items, but most moved on 22 Sep 2025: worth a second look. */
export const CHECK_RATES = new Set(["12", "28"]);

export const SUPPLY_TYPES: Record<SupplyType, string> = {
  b2b: "Business (registered buyer)",
  b2c: "Consumer (unregistered buyer)",
  sez_with_tax: "SEZ, with payment of IGST",
  sez_lut: "SEZ, under LUT (no IGST)",
  export_with_tax: "Export, with payment of IGST",
  export_lut: "Export, under LUT (no IGST)",
  deemed_export: "Deemed export",
};

export const UNITS = ["NOS", "PCS", "KGS", "LTR", "MTR", "SQM", "BOX", "SET", "HRS", "DAYS", "MON"] as const;

/**
 * Exact rupees with paise, as on a tax document: ₹1,85,000.00. Kept fixed on purpose (not the
 * company's number style): a GST quote is an Indian tax document, priced in rupees and written
 * in Indian grouping, the same on screen, in print and on the customer's link.
 */
export const rupees = (value: string | number | null | undefined) =>
  value === undefined ? HIDDEN_FOR_ROLE : new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Number(value ?? 0));

/** The server leaves a money field out when the person's role hides Deal value (field access). */
export const HIDDEN_FOR_ROLE = "Hidden for your role";

/** Paise from a typed rupee amount, without floating-point drift. */
export function toPaise(value: string): number {
  const clean = (value || "0").trim();
  if (!/^-?\d*(\.\d*)?$/.test(clean)) return 0;
  const [whole, part = ""] = clean.split(".");
  return Number(whole || "0") * 100 + Number((part + "00").slice(0, 2)) * (clean.startsWith("-") ? -1 : 1);
}

const roundHalfUp = (value: number) => Math.sign(value) * Math.round(Math.abs(value) + 1e-9);

export interface DraftLine {
  kind: "item" | "charge";
  quantity: string;
  unitPrice: string;
  discountKind: "pct" | "amount";
  discountValue: string;
  gstRate: string;
}

/** A preview of the server's figures while typing (the same order of rounding as crm/gst.py). */
export function previewTotals(lines: DraftLine[], quoteDiscount: string, mode: "intra" | "inter" | "zero") {
  const gross = lines.map((l) => roundHalfUp((parseFloat(l.quantity) || 0) * toPaise(l.unitPrice)));
  const own = lines.map((l, i) => {
    const v = parseFloat(l.discountValue) || 0;
    if (v <= 0) return 0;
    return Math.min(gross[i], l.discountKind === "pct" ? roundHalfUp((gross[i] * v) / 100) : toPaise(l.discountValue));
  });
  const bases = lines.map((l, i) => (l.kind === "item" ? gross[i] - own[i] : 0));
  const whole = bases.reduce((a, b) => a + b, 0);
  const total = Math.min(toPaise(quoteDiscount), whole);
  const shares = bases.map(() => 0);
  if (total > 0 && whole > 0) {
    const exact = bases.map((b) => (total * b) / whole);
    const floors = exact.map((e) => Math.floor(e));
    let left = total - floors.reduce((a, b) => a + b, 0);
    const order = exact.map((e, i) => [e - floors[i], i] as const).sort((a, b) => b[0] - a[0] || a[1] - b[1]);
    for (const [, i] of order) { if (left <= 0) break; floors[i] += 1; left -= 1; }
    floors.forEach((f, i) => (shares[i] = f));
  }
  let taxable = 0, cgst = 0, igst = 0;
  const perLine = lines.map((l, i) => {
    const t = gross[i] - own[i] - shares[i];
    const rate = parseFloat(l.gstRate) || 0;
    taxable += t;
    if (mode === "intra") cgst += roundHalfUp((t * rate) / 200);
    else if (mode === "inter") igst += roundHalfUp((t * rate) / 100);
    return t;
  });
  return { perLine, gross: gross.reduce((a, b) => a + b, 0), taxable, cgst, sgst: cgst, igst, total: taxable + 2 * cgst + igst };
}

export const paiseToRupees = (paise: number) => paise / 100;

export const can = (quote: Quote, action: QuoteAction) => quote.allowedActions.includes(action);

export const DELIVERY_LABEL: Record<string, string> = {
  queued: "Queued",
  sending: "Sending",
  accepted: "Handed over",
  sent: "Sent",
  delivered: "Delivered",
  read: "Read",
  failed: "Failed",
  unknown: "Unconfirmed",
};

/** Today on the company's clock, as YYYY-MM-DD. */
export const istToday = () => companyDay();

/** A day (a bare YYYY-MM-DD is read as that calendar day) in the company's date format. */
export const formatDay = (iso: string | null | undefined) => formatDate(iso);

export const formatMoment = (iso: string | null | undefined) =>
  formatDateTime(iso, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
