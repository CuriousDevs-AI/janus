import type { LeadSource } from "@/lib/types";

export interface Me {
  user: {
    id: string;
    name: string;
    email: string;
    email_verified_at: string | null;
    phone: string | null;
    timezone: string;
    language: string;
    avatar_url: string | null;
    bio?: string;
    title?: string;
  };
  tenant: {
    id: string;
    name: string;
    role: string;
    status: string;
    timezone: string;
    /** How the company writes dates and numbers (Company profile); read by lib/format. */
    dateFormat?: string;
    locale?: string;
    currency?: string;
    /** A sandbox copy of another company: nothing is sent from it (Business → Backups & sandbox). */
    sandbox?: boolean;
    /** Made by restoring a backup into a new company: a copy until its Owner closes it. */
    restored?: boolean;
    /** The person's role here opens the Portfolio (portfolio:read); read by lib/access. */
    portfolio?: boolean;
  };
  role: string;
  permissions: string[];
  tenants: Me["tenant"][];
  crms?: CrmBrief[];
  /** Two-step sign-in: on for this person; required by this company (then nothing else opens until it is on). */
  twoStep?: { enabled: boolean; required: boolean };
  /** What the company's plan does not include (server billing.plans.ENTITLEMENTS): key → the first plan that does. */
  locked?: Record<string, string>;
}
export type SourceKind = "embed" | "webhook" | "api_key" | "csv" | "oauth";
export type MappingTarget =
  | "name"
  | "phone"
  | "email"
  | "company"
  | "requirement"
  | "campaign"
  | "recording_url"
  | "recording_reference";
export interface FieldMapping {
  rawField: string;
  mapsTo: MappingTarget;
}
export interface Source {
  id: string;
  name: string;
  description: string;
  connectionKind: SourceKind;
  source:
    "website" | "webhook" | "phone_call" | "api" | "csv_import" | "whatsapp";
  status: "connected" | "available" | "disconnected";
  preset: string;
  fieldMapping: FieldMapping[];
  ingestUrl: string;
  webhookUrl: string | null;
  allowedOrigins: string[];
  eventIdField: string | null;
  lastEventAt: string | null;
  capturedLeads: number;
  signingSecret?: string | null;
  callbackUrl?: string | null;
  crmId?: string | null;
  crmName?: string | null;
  healthStatus?: "healthy" | "warning" | "error" | "paused" | "needs_setup" | null;
  lastErrorAt?: string | null;
  errorCount?: number;
}
export interface SourceMetrics {
  activeSources: number;
  pausedSources: number;
  totalLeadsCaptured: number;
  leadsToday: number;
  failedEvents: number;
  sourcesNeedingAttention: number;
}
export interface Preset {
  value: string;
  label: string;
  group: string;
  fieldMapping: FieldMapping[];
  eventIdField: string | null;
  instructions: string;
  documentationUrl: string | null;
}
export interface Lead {
  dealId: string | null;
  id: string;
  crmId?: string;
  customerId: string;
  contactName: string;
  phone: string | null;
  email: string | null;
  company: string;
  whatsappOptIn: boolean;
  doNotContact: boolean;
  consentSource: string | null;
  consentUpdatedAt: string | null;
  source: LeadSource;
  stage: string;
  ownerId: string | null;
  ownerName: string | null;
  requirement: string;
  requirementStatus: "received" | "evaluating" | "available" | "customizing" | "fulfilled";
  campaign: string | null;
  recordingUrl: string | null;
  recordingReference: string | null;
  createdAt: string;
  lastActivityAt: string;
  /** When someone agreed to follow up next, if a date was set. */
  nextFollowUpOn?: string | null;
  lostCategory?: import("@/lib/crm/lost-reasons").LostCategory | null;
  lostReason?: string;
  lostAt?: string | null;
  /** The stored lead score and grade; null until the worker has scored it. */
  score?: number | null;
  grade?: LeadGrade | null;
}
export interface Contact {
  id: string;
  name: string;
  phone: string | null;
  email: string | null;
  company: string;
  whatsappOptIn: boolean;
  /** Permission for marketing email (transactional email needs none). */
  emailOptIn?: boolean;
  /** The company (account) this person buys for, if any. */
  accountId?: string | null;
  doNotContact: boolean;
  consentSource: string | null;
  consentUpdatedAt: string | null;
  /** Whose billing profile the four fields below are: the company's (shared by everyone in it)
   *  or, for an individual customer, the person's own. One GST profile per customer. */
  billingOn?: "company" | "person";
  paymentTerms: string | null;
  creditLimit: number | null;
  gstin: string | null;
  placeOfSupply: string | null;
  archivedAt: string | null;
}
export interface IngestEvent {
  id: string;
  sourceId: string;
  receivedAt: string;
  status: "pending" | "processed" | "failed";
  result: string | null;
  customerId: string | null;
  leadId: string | null;
  reason: string | null;
  importId: string | null;
  rowNumber: number | null;
}
export interface Import {
  id: string;
  sourceId: string;
  fileName: string;
  totalRows: number;
  pendingRows: number;
  processedRows: number;
  failedRows: number;
  status: string;
  createdAt: string;
  duplicate?: boolean;
}
export interface APIKey {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  expiresAt: string | null;
  revokedAt: string | null;
  lastUsedAt: string | null;
  createdAt: string;
  key?: string;
}

export type WhatsAppProvider = "meta" | "meta_es" | "360dialog" | "gupshup" | "wati" | "doubletick" | "aisensy" | "interakt" | "email" | "messenger" | "instagram";
/** WhatsApp numbers, email inboxes, and Messenger / Instagram accounts connected with Facebook. */
export type ChatChannel = "whatsapp" | "email" | "messenger" | "instagram";
/** One WhatsApp number; `id` is the numberId used across chats. */
export interface WhatsAppConnection {
  id: string;
  label: string;
  /** A WhatsApp number, an email inbox, or a Messenger / Instagram account. */
  channel: ChatChannel;
  provider: WhatsAppProvider;
  providerLabel: string;
  isDefault: boolean;
  /** session, templates, media, inbound, reactions, read_receipts, typing */
  capabilities: string[];
  /** "not_routed": Meta says replies on this number go to another provider (131070). */
  routingStatus: "ok" | "not_routed" | null;
  qualityRating: string | null;
  messagingLimit: string | null;
  healthCheckedAt: string | null;
  wabaId: string;
  phoneNumberId: string;
  displayPhone: string;
  verifiedName: string;
  status: "connected" | "available" | "disconnected" | string;
  callbackUrl: string;
  webhookVerifiedAt: string | null;
  verifyToken?: string | null;
  webhookRegistered?: boolean | null;
  /** What someone must do about this number, in plain words ("" when nothing). */
  attention?: string;
  /** A number that stays on the phone: where its past chats are. */
  pastChats?: "asking" | "importing" | "done" | "off" | "late" | null;
  pastChatsProgress?: number | null;
}
export interface WhatsAppTemplate {
  name: string;
  language: string;
  body: string;
  header: string;
  footer: string;
  parameterCount: number;
}
export interface WhatsAppConversation {
  id: string;
  contactId: string;
  name: string;
  phone: string | null;
  company: string;
  ownerId: string | null;
  ownerName: string | null;
  status: ChatStatus;
  assignedUserId: string | null;
  assignedUserName: string | null;
  unreadCount: number;
  priority: "normal" | "high" | "urgent";
  lastMessageBody: string | null;
  whatsappOptIn: boolean;
  doNotContact: boolean;
  consentSource: string | null;
  consentUpdatedAt: string | null;
  lastMessageAt: string;
  lastInboundAt: string | null;
  replyWindowEndsAt: string | null;
  /** Messenger / Instagram with Meta's Human Agent approval: a person may still reply until. */
  extendedWindowEndsAt?: string | null;
  tags: ConversationTag[];
  leadId: string | null;
  leadStage: string | null;
  crmId: string | null;
  crmName: string | null;
  snoozedUntil: string | null;
  closedReason: CloseReason | null;
  optedOut: boolean;
  assignedAt: string | null;
  /** The customer has been waiting for an answer since. */
  awaitingSince: string | null;
  slaDueAt: string | null;
  numberId: string | null;
  numberLabel: string | null;
  channel: ChatChannel;
  email: string | null;
  /** WhatsApp: their username, when they have one. */
  username?: string | null;
  /** They write from a WhatsApp username and have not shared their phone number. */
  numberNotShared?: boolean;
  canAskNumber?: boolean;
  /** Email chats: the latest subject. */
  subject: string | null;
  members: ChatMember[];
}
export type ChatStatus = "open" | "pending" | "snoozed" | "closed";
export type ChatView = "overdue" | "mine" | "unassigned" | "collaborating" | "mentions" | "snoozed" | "closed" | "all";
export type ChatViewCounts = Record<ChatView, number>;
export type CloseReason = "resolved" | "deal_won" | "deal_lost" | "no_response" | "spam" | "duplicate" | "other";
export const CLOSE_REASONS: { value: CloseReason; label: string }[] = [
  { value: "resolved", label: "Resolved" },
  { value: "deal_won", label: "Deal won" },
  { value: "deal_lost", label: "Deal lost" },
  { value: "no_response", label: "No response" },
  { value: "spam", label: "Spam" },
  { value: "duplicate", label: "Duplicate" },
  { value: "other", label: "Other" },
];
export interface ChatMember { userId: string; name: string; addedBy: string | null; createdAt: string }
export type AgentState = "available" | "busy" | "away";
export interface ChatAgent { userId: string; name: string; status: AgentState; openChats: number; maxOpen: number }
export interface ChatUsage { serviceThisMonth: number; templatesThisMonth: number; freeServicePerMonth: number }
export interface AgentStatus { status: AgentState; maxOpen: number; openChats: number }
export interface WhatsAppMessage {
  id: string;
  /** inbound/outbound reach the customer; note and system are seen only by the team. */
  direction: "inbound" | "outbound" | "note" | "system";
  kind: string;
  body: string;
  status: string;
  errorCode: string | null;
  createdAt: string;
  senderId: string | null;
  senderName: string | null;
  event: string | null;
  mentions: string[];
  media: ChatMediaFile | null;
  replyTo: { id: string; direction: string; body: string; kind: string } | null;
  /** The latest reaction from each side: { customer: "👍", team: "🙏" }. */
  reactions: Record<string, string>;
  /** "phone" when typed in the WhatsApp Business app on the same number. */
  source: "janus" | "phone";
  subject: string | null;
  /** Sent or written by a workflow: its name. */
  automation: string | null;
}
export interface ChatMediaFile {
  id: string;
  kind: "image" | "video" | "audio" | "document" | "sticker";
  mimeType: string;
  filename: string;
  sizeBytes: number | null;
  status: "pending" | "stored" | "failed";
  errorCode: string | null;
}
export interface ConversationNote {
  id: string;
  userId: string;
  userName: string;
  body: string;
  createdAt: string;
}
export interface ConversationTag {
  id: string;
  name: string;
  color: string;
}
export interface QuickReply {
  id: string;
  title: string;
  body: string;
  shared: boolean;
  /** Written by me: only the author edits or deletes it. */
  mine: boolean;
  createdAt: string;
}

export interface Deal {
  id: string;
  crmId?: string;
  leadId: string;
  customerId: string;
  customerName: string;
  company: string;
  phone: string | null;
  ownerId: string | null;
  ownerName: string | null;
  name: string;
  amount: string;
  stage: import("@/lib/types").DealStage;
  expectedCloseAt: string | null;
  lostCategory?: import("@/lib/crm/lost-reasons").LostCategory | null;
  lostReason: string;
  lostAt?: string | null;
  requirement: string;
  requirementStatus: RequirementStatus;
  dealType?: DealType;
  forecastCategory?: string;
  /** True when a person set the forecast category; otherwise the stage decides it. */
  forecastCategoryLocked?: boolean;
  nextStep?: string | null;
  version: number;
  createdAt: string;
  updatedAt: string;
  /** When the deal was won; won figures are dated by this, never by the last edit. */
  wonAt?: string | null;
  closedAt?: string | null;
}
export interface DealEvent {
  id: string;
  action: string;
  userId: string | null;
  userName: string | null;
  details: Record<string, string | number | boolean>;
  createdAt: string;
}

export interface LeadEvent {
  id: string;
  action: string;
  userId: string | null;
  userName: string | null;
  details: Record<string, string | number | boolean>;
  createdAt: string;
  /** The change in words, where the details cannot say it (an assignment: from whom to whom). */
  summary?: string;
}

export type ActivityKind = "call" | "meeting" | "email" | "task" | "note";
export type ActivityPriority = "low" | "normal" | "high";
export type ActivitySource = "manual" | "follow_up" | "sequence" | "automation" | "ai";
export type ActivityScope = "mine" | "team" | "all";
export type ActivityBucket = "overdue" | "today" | "upcoming" | "later" | "no_date" | "done";
export interface Activity {
  id: string;
  kind: ActivityKind;
  subject: string;
  description: string;
  leadId: string | null;
  leadName: string | null;
  dealId: string | null;
  dealName: string | null;
  contactId: string | null;
  contactName: string | null;
  contactPhone: string | null;
  ownerId: string | null;
  ownerName: string | null;
  assignedTo: string | null;
  assigneeName: string | null;
  createdBy: string | null;
  completedBy: string | null;
  dueAt: string | null;
  allDay: boolean;
  completedAt: string | null;
  outcome: string | null;
  outcomeNote: string;
  durationSeconds: number | null;
  priority: ActivityPriority;
  source: ActivitySource;
  rescheduleCount: number;
  remindAt: string | null;
  nextActivityId: string | null;
  crmId: string | null;
  location: string;
  createdAt: string;
  /** The call's recording (call transcription), when Janus has one. */
  recording?: { id: string; status: string; statusLabel: string; working: boolean } | null;
}
export interface ActivitySummary {
  overdue: number;
  today: number;
  upcoming: number;
  later: number;
  noDate: number;
  doneToday: number;
}
export interface ActivityTeamMember {
  userId: string;
  userName: string;
  open: number;
  overdue: number;
  doneToday: number;
  doneWeek: number;
  completionPct: number;
  callsConnected: number;
  /** New leads of theirs nobody has contacted yet. */
  toContact: number;
}

export interface CrmTag {
  id: string;
  name: string;
  color: string;
}

export type DealType = "new" | "renewal" | "upsell" | "cross_sell";
export type GstSlab = 0 | 3 | 5 | 12 | 18 | 28;
export const GST_SLABS: GstSlab[] = [0, 3, 5, 12, 18, 28];

export interface DealSplit {
  userId: string;
  name: string;
  sharePct: string;
  amount: string;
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

export interface CrmProduct {
  id: string;
  name: string;
  sku: string | null;
  description: string;
  unitPrice: string;
  /** HSN (goods) or SAC (services) code. */
  hsn?: string | null;
  taxPct: string;
  unit: string;
  active: boolean;
  createdAt: string;
}

export interface DealItem {
  id: string;
  productId: string | null;
  productName: string | null;
  description: string;
  quantity: string;
  unitPrice: string;
  discountPct: string;
  hsn?: string | null;
  unit?: string | null;
  gstRate?: GstSlab;
  /** Taxable value: after discount, before GST. */
  lineTotal: string;
  createdAt: string;
  /** The price book's price the line is measured against; null when no book priced it. */
  listPrice?: string | null;
  priceBookId?: string | null;
  priceBookName?: string | null;
  /** The line's discount from the book price (or its own discount without a book). */
  bookDiscountPct?: string | null;
  /** Above the deal owner's discount limit: the quote made from the deal needs approval. */
  needsApproval?: boolean;
  limitPct?: string | null;
}

export interface CrmQuote {
  id: string;
  dealId: string;
  number: string;
  version: number;
  status: "draft" | "sent" | "accepted" | "rejected" | "expired";
  validUntil: string | null;
  notes: string;
  /** CGST + SGST when true, IGST when false; null on quotes made before GST was worked out. */
  sameState?: boolean | null;
  taxable?: string;
  cgst?: string;
  sgst?: string;
  igst?: string;
  total: string;
  dealName?: string | null;
  customerName?: string | null;
  sentAt?: string | null;
  acceptedAt?: string | null;
  invoiceId?: string | null;
  invoiceNumber?: string | null;
  createdBy: string | null;
  createdByName: string | null;
  createdAt: string;
  updatedAt: string | null;
  items: QuoteItem[];
}

export interface QuoteItem {
  id: string;
  description: string;
  hsn?: string | null;
  quantity: string;
  unitPrice: string;
  discountPct: string;
  taxPct: string;
  lineTotal: string;
}

export interface QuoteVersion {
  id: string;
  quoteId: string;
  version: number;
  snapshot: Record<string, unknown>;
  createdBy: string | null;
  createdAt: string;
}

export interface Ticket {
  id: string;
  number: string;
  subject: string;
  priority: import("@/lib/types").TicketPriority;
  status: import("@/lib/types").TicketStatus;
  assignee: string | null;
  resolution: string | null;
  openedBy: string | null;
  raisedOn: string;
  description: string;
  contactId: string | null;
  contactName: string | null;
  createdAt: string;
}

export interface LeadDetail {
  lead: Lead;
  deal: Deal | null;
  notes: LeadNote[];
  activities: Activity[];
  tags: CrmTag[];
}

/** A note as a lead or deal shows it: written on the lead, its deal, or the customer as a whole. */
export interface LeadNote {
  id: string;
  body: string;
  author: string | null;
  nextFollowUpOn: string | null;
  createdAt: string;
  about?: "lead" | "deal" | "customer";
}

export interface CustomerNote {
  id: string;
  body: string;
  author: string | null;
  createdAt: string;
  about?: "lead" | "deal" | "customer";
  leadId?: string | null;
  dealId?: string | null;
  nextFollowUpOn?: string | null;
}

export type RequirementStatus = "received" | "evaluating" | "available" | "customizing" | "fulfilled";

export type FeedbackStatus = "received" | "reviewing" | "responded" | "closed";
export type IssueStatus = "reported" | "assigned" | "working" | "fixed" | "closed";

export interface ContactEntry {
  id: string;
  contactId: string;
  entryType: "feedback" | "issue";
  subject: string;
  body: string;
  status: string;
  priority: "low" | "normal" | "high" | "urgent";
  assignedTo: string | null;
  createdBy: string | null;
  resolvedAt: string | null;
  createdAt: string;
}

export interface ContactLeadSummary {
  id: string;
  crmId?: string;
  stage: string;
  source: string;
  requirement: string;
  requirementStatus: RequirementStatus;
  createdAt: string;
  dealId: string | null;
  dealName: string | null;
  dealAmount: string | null;
  dealStage: string | null;
}

export interface LeadNoteWithLead {
  id: string;
  leadId: string;
  body: string;
  author: string | null;
  nextFollowUpOn: string | null;
  createdAt: string;
  about?: "lead" | "deal";
  dealId?: string | null;
}

export interface ContactDetail {
  contact: Contact;
  leads: ContactLeadSummary[];
  notes: CustomerNote[];
  activities: Activity[];
  leadNotes: LeadNoteWithLead[];
  /** after_id for older notes (GET /contacts/{id}/notes), or null when these are all. */
  notesAfterId?: string | null;
  tags: CrmTag[];
  totalDealValue: string;
  openDealValue: string;
}

export interface CustomerAccount {
  full: boolean;
  invoices: number;
  overdueInvoices: number;
  oldestOverdueDays: number;
  invoiced: string | null;
  paid: string | null;
  credited: string | null;
  due: string | null;
  overdue: string | null;
  lastInvoiceOn: string | null;
}

export interface CustomerListRow {
  contactId: string;
  name: string;
  phone: string | null;
  email: string | null;
  company: string;
  leadCount: number;
  dealCount: number;
  dealValue: string;
  dealStage: string | null;
  stage: string;
  ownerId: string | null;
  ownerName: string | null;
  lastActivityAt: string | null;
  nextFollowUpOn: string | null;
  source: string | null;
  tags: CrmTag[];
}

export type LeadGrade = "hot" | "warm" | "cold";

/** One push up or down on a lead score: "Came from IndiaMART" +10. */
export interface ScoreReason {
  key: string;
  label: string;
  points: number;
}

/** GET /leads/{id}/score: the stored score, its grade and why (crm/scoring.py). */
export interface LeadScore {
  leadId: string;
  score: number;
  factors: Record<string, number>;
  calculatedAt: string;
  grade: LeadGrade | null;
  reasons: ScoreReason[];
  /** How it was really made: a learned or blend model without enough history scores by rules. */
  method: "rules" | "learned" | "blend";
  rulesScore: number | null;
  learnedScore: number | null;
  modelVersion: number;
}

export interface SalesTarget {
  id: string;
  ownerId: string | null;
  ownerName?: string;
  period: string;
  targetAmount: string;
}

export interface ForecastData {
  period: string;
  targetAmount: string;
  /** Where the target came from: "person", "workspace", "company", "people" (sum of the goals of the people in view) or "" when none is set. */
  targetOf?: string;
  wonToDate: string;
  weightedPipeline: string;
  gap: string;
  stageBreakdown: Array<{
    stage: string;
    count: number;
    value: string;
    weight: number;
    weightedValue: string;
  }>;
  /** Won so far plus this month's deals marked Commit. */
  commit: string;
  /** Commit plus this month's deals marked Best case. */
  bestCase: string;
  /** Open deals whose close date passed before this month. */
  slipped: ForecastBucket;
  /** Open deals with no close date. */
  undated: ForecastBucket;
}

export interface ForecastBucket {
  count: number;
  value: string;
  deals: { id: string; name: string; amount: string; stage: string; owner: string | null; expectedCloseAt: string | null }[];
}

/** One person's month, exactly as /forecast/reps sends it. */
export interface RepAttainment {
  ownerId: string;
  name: string;
  targetAmount: string;
  wonAmount: string;
  weightedPipeline: string;
  /** null: no target for the month. */
  attainmentPct: string | null;
}

export interface CustomFieldDef {
  id: string;
  entityType: string;
  fieldName: string;
  fieldType: string;
  fieldOptions: unknown;
  /** A dropdown's choices. */
  options: string[];
  required: boolean;
  sortOrder: number;
  active: boolean;
}

/** One custom field's value on a lead, customer or deal. */
export interface CustomFieldValue {
  fieldDefId: string;
  fieldName: string;
  fieldType: string;
  valueText: string | null;
  valueNumber: string | null;
  valueDate: string | null;
}

export interface CustomFieldValue {
  fieldDefId: string;
  fieldName: string;
  fieldType: string;
  valueText: string | null;
  valueNumber: string | null;
  valueDate: string | null;
}

export interface CrmAttachment {
  id: string;
  entityType: string;
  entityId: string;
  filename: string;
  contentType: string;
  sizeBytes: number;
  uploadedBy: string;
  createdAt: string;
  /** "file": an upload (download at /attachments/{id}/file); "link": a URL kept elsewhere. */
  kind?: "file" | "link";
  url?: string | null;
  note?: string;
  /** What the document is (Proposal, Contract, ...). */
  category?: string | null;
  uploadedByName?: string | null;
}

export interface WebFormFieldConfig {
  name: string;
  label: string;
  type: string;
  required: boolean;
  mapTo?: string | null;
}

export interface WebForm {
  id: string;
  name: string;
  slug: string;
  fieldsConfig: WebFormFieldConfig[];
  redirectUrl: string | null;
  notifyEmail: string | null;
  active: boolean;
  submissionCount: number;
  createdBy: string;
  createdAt: string;
  updatedAt: string;
}

export interface CrmBrief {
  id: string;
  name: string;
  slug: string;
  isDefault: boolean;
  role: string | null;
}

export interface CrmWorkspace {
  id: string;
  name: string;
  slug: string;
  description: string;
  pipelineStages: import("@/lib/hooks/use-pipeline-config").PipelineStage[];
  winStage: string;
  isDefault: boolean;
  active: boolean;
  /** How new leads from sources get an owner. */
  assignmentMode?: "source_owner" | "round_robin";
  assignmentMembers?: string[];
  /** Who uses this CRM: its members, or, when it has none, the active people with CRM access. */
  memberCount?: number;
  /** True when the CRM has no members, so everyone with CRM access uses it. */
  membersOpen?: boolean;
  leadCount?: number;
  dealCount?: number;
  createdByName?: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface TeamMember {
  id: string;
  user_id: string;
  name: string;
  role: string;
  status: string;
}

export interface CrmMember {
  id: string;
  crmId: string;
  membershipId: string;
  userId: string | null;
  memberName: string | null;
  role: string;
  createdAt: string;
}

export interface DuplicateEntity {
  id: string;
  name: string;
  phone: string | null;
  email: string | null;
  company: string | null;
  leadCount: number;
}

export interface JourneyEvent {
  id: string;
  action: string;
  title: string;
  detail: string;
  userId: string | null;
  userName: string | null;
  createdAt: string;
}

export interface DuplicateGroup {
  id: string;
  entityType: string;
  matchField: string;
  matchValue: string;
  entityIds: string[];
  entities: DuplicateEntity[];
  status: string;
}

/** GET/POST /duplicates/scan: when customers were last checked, and whether a check is waiting. */
export interface DuplicateScan {
  scannedAt: string | null;
  scanning: boolean;
}

// Analytics endpoints
export interface RevenueTrendPoint {
  month: string;
  wonDeals: number;
  wonValue: string;
  cumulativeValue: string;
}

export interface CycleTrendPoint {
  month: string;
  avgDays: number | null;
  deals: number;
}

export interface ActivityKindStats {
  kind: string;
  count: number;
  completed: number;
}


// Message templates
export type TemplateChannel = "email" | "whatsapp" | "instagram";
export type TemplateStatus = "draft" | "active" | "ready" | "submitted" | "pending_review" | "approved" | "rejected" | "paused" | "disabled" | "archived";

export interface WhatsAppButton {
  type: string;
  text: string;
  url?: string;
  phone_number?: string;
}

export interface WhatsAppComponents {
  header?: { type: string; text?: string; url?: string };
  body: string;
  footer?: string;
  buttons: WhatsAppButton[];
}

export interface MessageTemplate {
  id: string;
  name: string;
  channel: TemplateChannel;
  category: string | null;
  language: string;
  description: string;
  status: TemplateStatus;
  subject: string;
  preheader: string;
  senderName: string;
  senderEmail: string;
  replyTo: string;
  bodyHtml: string;
  bodyText: string;
  components: WhatsAppComponents | null;
  variables: string[];
  tags: string[];
  folder: string | null;
  providerTemplateId: string | null;
  providerStatus: string | null;
  rejectionReason: string | null;
  submittedAt: string | null;
  approvedAt: string | null;
  qualityRating: string | null;
  version: number;
  usageCount: number;
  createdBy: string;
  updatedBy: string | null;
  createdAt: string;
  updatedAt: string;
  archivedAt: string | null;
}

export interface TemplateSummary {
  total: number;
  active: number;
  draft: number;
  pendingApproval: number;
  rejected: number;
  archived: number;
  byChannel: Record<string, number>;
}

export interface TemplateValidationResult {
  valid: boolean;
  errors: string[];
  warnings: string[];
}

// Channel connections
export interface ChannelConnection {
  id: string;
  channel: string;
  provider: string;
  name: string;
  status: string;
  phoneNumberId: string | null;
  wabaId: string | null;
  displayPhone: string | null;
  verifiedName: string | null;
  connectionMode: string | null;
  phoneQuality: string | null;
  messagingLimit: string | null;
  sendingDomain: string | null;
  senderEmail: string | null;
  senderName: string | null;
  spfVerified: boolean;
  dkimVerified: boolean;
  dmarcVerified: boolean;
  webhookVerifiedAt: string | null;
  createdAt: string;
}

export interface SendingDomain {
  id: string;
  domain: string;
  verified: boolean;
  spfOk: boolean;
  dkimOk: boolean;
  dmarcOk: boolean;
  dnsRecords: { type: string; name: string; value: string }[];
  checkedAt: string | null;
}

// Sequence enrollments

