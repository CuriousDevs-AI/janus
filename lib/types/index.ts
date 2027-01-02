// Core domain types for the Janus (CuriousDevs) customer operations platform.
// This is the shared contract between stores, API responses, and every UI module.

export type ID = string;

// ---------------------------------------------------------------------------
// Tenant / Auth / RBAC
// ---------------------------------------------------------------------------

export type Role =
  | "owner"
  | "admin"
  | "ceo"
  | "business_manager"
  | "product_manager"
  | "sales_manager"
  | "sales_agent"
  | "support_agent"
  | "finance"
  | "analyst"
  | "read_only";

export interface Tenant {
  id: ID;
  name: string;
  industry: string;
  companySize: string;
  timezone: string;
  businessHours: { start: string; end: string };
  defaultChannel: ChannelType;
  plan: "starter" | "growth" | "enterprise";
  environment: "live" | "demo";
}

export interface User {
  id: ID;
  name: string;
  email: string;
  role: Role;
  title?: string;
  avatarColor: string;
  online?: boolean;
}

// ---------------------------------------------------------------------------
// Identity / Company / Customer
// ---------------------------------------------------------------------------

export interface Company {
  id: ID;
  name: string;
  domain: string;
  industry: string;
  size: string;
  location: string;
  logoLetter: string;
}

export type ConsentChannel = "email" | "whatsapp" | "sms" | "call";

export interface Consent {
  preferredChannel: ChannelType;
  marketing: boolean;
  transactional: boolean;
  optedOut: ConsentChannel[];
}

export type HealthCategory =
  | "healthy"
  | "at_risk"
  | "high_risk"
  | "inactive"
  | "expansion";

export interface CustomerHealth {
  score: number; // 0-100
  category: HealthCategory;
  engagement: number;
  supportLoad: number;
  usage: number;
  paymentHealth: number;
  sentiment: "positive" | "stable" | "negative";
  trend: "up" | "down" | "flat";
  churnRisk: number; // 0-100
  upsellSignal: boolean;
}

/**
 * The unified Person/Customer identity — the thread that connects
 * lead -> deal -> communication -> support -> retention across the app.
 */
export interface Customer {
  id: ID;
  name: string;
  email: string;
  phone: string;
  title?: string;
  companyId: ID;
  avatarColor: string;
  ownerId: ID;
  stage: "lead" | "qualified" | "opportunity" | "customer" | "lost";
  source: LeadSource;
  campaign?: string;
  firstTouchAt: string;
  consent: Consent;
  health: CustomerHealth;
  tags: string[];
  externalIds?: Record<string, string>;
}

// ---------------------------------------------------------------------------
// Lead
// ---------------------------------------------------------------------------

export type LeadSource =
  | "website"
  | "whatsapp"
  | "email"
  | "phone_call"
  | "webhook"
  | "api"
  | "csv_import"
  | "meta_lead_ads"
  | "messenger"
  | "instagram_dm"
  | "indiamart"
  | "manual"
  | "referral"
  | "booking_link";

export type LeadStage =
  | "new"
  | "contacted"
  | "qualified"
  | "converted"
  | "lost";

export interface ScoreReason {
  label: string;
  signal: "positive" | "negative" | "neutral";
}

export interface Lead {
  id: ID;
  customerId: ID;
  source: LeadSource;
  campaign?: string;
  stage: LeadStage;
  score: number;
  scoreReasons: ScoreReason[];
  ownerId: ID;
  createdAt: string;
  lastActivityAt: string;
  intent: "high" | "medium" | "low";
  budgetSignal: "known" | "unknown" | "constrained";
  decisionMaker?: string;
  requirement: string;
  dealId?: ID;
}

// ---------------------------------------------------------------------------
// Deal / Pipeline
// ---------------------------------------------------------------------------

export type DealStage =
  | "new"
  | "qualified"
  | "demo"
  | "proposal"
  | "negotiation"
  | "approval"
  | "won"
  | "lost"
  | (string & {});

export interface DealTask {
  id: ID;
  title: string;
  done: boolean;
  dueAt?: string;
}

// ---------------------------------------------------------------------------
// HR & People workspace (UI contract; backend-ready)
// ---------------------------------------------------------------------------

export type HrDemoRole =
  | "owner"
  | "business_manager"
  | "hr_manager"
  | "reporting_manager"
  | "payroll_admin"
  | "finance_viewer"
  | "employee";

export type EmployeeStatus = "active" | "onboarding" | "notice" | "archived";
export type DocumentVisibility =
  | "employee"
  | "employee_manager"
  | "hr"
  | "payroll"
  | "business_management"
  | "selected_roles";
export type SignatureStatus =
  | "draft"
  | "sent"
  | "viewed"
  | "partially_signed"
  | "signed"
  | "rejected"
  | "expired"
  | "cancelled";
export type ApprovalStatus = "pending" | "approved" | "rejected" | "needs_clarification";

export interface HrEmployee {
  id: ID;
  name: string;
  email: string;
  phone: string;
  title: string;
  department: string;
  branch: string;
  managerId: ID | null;
  managerName: string | null;
  status: EmployeeStatus;
  employmentType: "full_time" | "part_time" | "contract";
  joiningDate: string;
  location: string;
  avatarColor: string;
  /** YYYY-MM-DD. Optional so older records keep working. */
  birthDate?: string;
  salaryMonthly: number;
  /** Earlier pay, so old payslips stay correct after a revision. Each entry applies from the first month on or after `from`. */
  salaryHistory?: { from: string; salaryMonthly: number }[];
  /** For payslips and the salary payout. Only the person and HR can read these. */
  pan?: string;
  uan?: string;
  /** The ESI insurance number (10 digits), for people under ESI. */
  esiNumber?: string;
  bankName?: string;
  bankAccountLast4?: string;
  taxRegime?: "new" | "old";
  onboardingPercent: number;
  documentsDue: number;
}

export interface HrCandidate {
  id: ID;
  name: string;
  email: string;
  phone: string;
  role: string;
  department: string;
  stage: "screening" | "interview" | "offer" | "accepted" | "rejected";
  ownerName: string;
  score: number;
  updatedAt: string;
  convertedEmployeeId?: ID;
}

export interface HrAttendanceRecord {
  id: ID;
  employeeId: ID;
  employeeName: string;
  date: string;
  status: "present" | "late" | "absent" | "on_leave" | "holiday";
  checkIn: string | null;
  checkOut: string | null;
  shift: string;
  overtimeHours: number;
  anomaly: string | null;
}

export interface HrLeaveRequest {
  id: ID;
  employeeId: ID;
  employeeName: string;
  managerId: ID | null;
  managerName: string;
  /** The id of a leave type HR has set up, for example "casual". */
  type: string;
  from: string;
  to: string;
  days: number;
  reason: string;
  status: ApprovalStatus;
  step: "manager" | "hr" | "finance" | "complete";
  /** The approval levels this request passes, fixed when it is made. Older requests have none. */
  route?: { kind: "person" | "hr"; id?: string; name: string; label: string }[];
  /** Which level of `route` is deciding now. */
  level?: number;
  /** The day the request reached its current level. Used to time escalation. */
  levelAt?: string;
  createdAt: string;
}

export interface HrDocument {
  id: ID;
  employeeId: ID;
  employeeName: string;
  name: string;
  category: string;
  visibility: DocumentVisibility;
  version: number;
  status: "current" | "expiring" | "missing" | "archived";
  signatureStatus: SignatureStatus;
  issuedAt: string | null;
  expiresAt: string | null;
  ownerName: string;
  acknowledgedAt: string | null;
}

export interface HrOnboardingTask {
  id: ID;
  employeeId: ID;
  employeeName: string;
  title: string;
  ownerRole: "employee" | "manager" | "hr" | "finance" | "it";
  status: "todo" | "in_progress" | "done";
  dueAt: string;
}

export interface HrPayrollIssue {
  id: ID;
  employeeId: ID;
  employeeName: string;
  severity: "high" | "medium" | "low";
  title: string;
  detail: string;
  status: "open" | "resolved" | "deferred";
  amountDelta: number;
}

export interface HrLoan {
  id: ID; employeeId: ID; employeeName: string; type: "salary_advance" | "festival_advance" | "emergency_loan" | "personal_loan";
  amount: number; reason: string; repaymentMonths: number; requestedAt: string;
  status: "pending" | "approved" | "disbursed" | "repaying" | "closed" | "rejected";
  approvedBy: string | null; approvedAt: string | null; rejectedReason?: string;
  /** Payroll takes `monthlyEmi` from the month after approval, and adds it to `totalRepaid`. */
  monthlyEmi: number; totalRepaid: number;
}
export interface HrAssetRequest {
  id: ID; employeeId: ID; employeeName: string;
  category: "laptop" | "phone" | "monitor" | "headset" | "id_card" | "access_card" | "other";
  reason: string; urgency: "normal" | "urgent";
  status: "requested" | "manager_approved" | "it_processing" | "issued" | "rejected";
  requestedAt: string; approvedBy: string | null; approvedAt: string | null;
}
export interface HrTrainingProgram { id: ID; title: string; description: string; type: "mandatory" | "optional"; mode: "online" | "classroom"; durationHours: number; createdAt: string; dueAt: string | null }
export interface HrTrainingAssignment { id: ID; programId: ID; employeeId: ID; status: "assigned" | "in_progress" | "completed"; assignedAt: string; completedAt: string | null }
export interface HrShift { id: ID; name: string; start: string; end: string; grace: number; overtimeAfter: number; color: string }
/** One person's shifts through the week, Monday first; null is a weekly off. The id is the employee's. */
export interface HrRosterRow { id: ID; days: (ID | null)[] }
export interface HrShiftSwap { id: ID; /** Who asks. */ employeeId: ID; fromName: string; toId: ID; toName: string; date: string; shiftFrom: string; shiftTo: string; status: "pending" | "approved" | "rejected"; requestedAt: string }
/** What someone plans to claim against their tax for a year; the id is the year and the employee. */
export interface HrTaxDeclaration {
  id: ID; employeeId: ID; employeeName: string; year: number; regime: "old" | "new";
  /** Declared rupees and proof files by section. */
  amounts: Record<string, number>; proofs: Record<string, { key: string; name: string }>;
  status: "draft" | "submitted" | "verified" | "rejected"; note?: string;
}

export interface HrPayrollRun {
  id: ID;
  month: string;
  status: "draft" | "review" | "approved" | "locked";
  employeeCount: number;
  gross: number;
  deductions: number;
  net: number;
  deltaPercent: number;
  issueCount: number;
  updatedAt: string;
}

export interface HrWhatsAppAction {
  id: ID;
  employeeId: ID;
  employeeName: string;
  action: "leave" | "payslip" | "policy" | "announcement" | "onboarding";
  status: "queued" | "sent" | "delivered" | "approved";
  createdAt: string;
}

export type HrExpenseStatus = "submitted" | "manager_review" | "hr_review" | "approved" | "rejected" | "paid";
export interface HrExpenseClaim {
  id: ID;
  employeeId: ID;
  employeeName: string;
  /** The person who approved the claim; they cannot also mark it paid. */
  approvedById?: ID;
  category: "travel" | "meals" | "phone" | "supplies" | "other";
  amount: number;
  /** Missing on a claim saved before the server asked for it. */
  submittedAt?: string;
  status: HrExpenseStatus;
  approverName: string;
  receiptAttached: boolean;
}

export interface HrSignatureAudit {
  id: ID;
  documentId: ID;
  documentName: string;
  employeeName: string;
  event: "sent" | "viewed" | "signed" | "rejected" | "cancelled";
  actorName: string;
  occurredAt: string;
  device: string;
}

export interface HrComplianceItem {
  id: ID;
  title: string;
  jurisdiction: string;
  dueAt: string;
  ownerName: string;
  status: "upcoming" | "due" | "filed" | "attention";
  detail: string;
}

export interface Deal {
  id: ID;
  name: string;
  customerId: ID;
  ownerId: ID;
  stage: DealStage;
  amount: number;
  probability: number;
  expectedCloseAt: string;
  createdAt: string;
  lastActivityAt: string;
  lostReason?: string;
  tasks: DealTask[];
  nextAction?: string;
}

// ---------------------------------------------------------------------------
// Communication: Conversations / Messages
// ---------------------------------------------------------------------------

export type ChannelType =
  | "website_chat"
  | "email"
  | "whatsapp"
  | "call"
  | "meeting"
  | "internal_note";

export type ConversationCategory = "sales" | "support" | "general";

export interface Conversation {
  id: ID;
  customerId: ID;
  channel: ChannelType;
  category: ConversationCategory;
  subject?: string;
  unreadCount: number;
  priority: "low" | "normal" | "high" | "urgent";
  lastMessageAt: string;
  lastMessagePreview: string;
  assignedToId?: ID;
  aiActive: boolean;
  status: "active" | "waiting" | "resolved";
  externalThreadId: string;
}

export type MessageSender =
  | { type: "customer"; customerId: ID }
  | { type: "ai"; agentId: ID }
  | { type: "human"; userId: ID }
  | { type: "system" };

export interface Message {
  id: ID;
  conversationId: ID;
  channel: ChannelType;
  sender: MessageSender;
  direction: "inbound" | "outbound";
  content: string;
  createdAt: string;
  attachments?: { name: string; size: string }[];
  aiMeta?: {
    confidence?: number;
    toolCalls?: string[];
    knowledgeUsed?: string[];
  };
  systemMeta?: {
    kind: "meeting_scheduled" | "deal_updated" | "ticket_created" | "note";
    label: string;
  };
  externalMessageId: string;
}

// ---------------------------------------------------------------------------
// Activity Timeline
// ---------------------------------------------------------------------------

export type ActivityType =
  | "lead_created"
  | "identity_resolved"
  | "ai_qualified"
  | "message"
  | "stage_changed"
  | "deal_created"
  | "proposal_sent"
  | "approval_requested"
  | "approval_decided"
  | "meeting_scheduled"
  | "deal_won"
  | "deal_lost"
  | "customer_created"
  | "onboarding_started"
  | "ticket_created"
  | "ticket_escalated"
  | "ticket_resolved"
  | "ai_action"
  | "human_action"
  | "automation_run"
  | "note_added"
  | "health_changed";

export type ActivityActor =
  | { type: "ai"; agentId: ID; agentName: string }
  | { type: "human"; userId: ID; userName: string }
  | { type: "system" }
  | { type: "customer" };

export interface Activity {
  id: ID;
  customerId: ID;
  type: ActivityType;
  actor: ActivityActor;
  title: string;
  description?: string;
  createdAt: string;
  relatedId?: ID;
  relatedKind?: "lead" | "deal" | "ticket" | "conversation" | "approval";
  meta?: Record<string, string | number | boolean>;
}

// ---------------------------------------------------------------------------
// Support / Tickets
// ---------------------------------------------------------------------------

export type TicketStatus =
  | "open"
  | "ai_handling"
  | "waiting_customer"
  | "escalated"
  | "in_progress"
  | "resolved"
  | "closed";

export type TicketPriority = "low" | "medium" | "high" | "urgent";

export interface TicketAction {
  id: ID;
  actor: ActivityActor;
  label: string;
  createdAt: string;
}

export interface Ticket {
  id: ID;
  number: string;
  customerId: ID;
  subject: string;
  description: string;
  priority: TicketPriority;
  status: TicketStatus;
  assigneeId?: ID;
  aiConfidence?: number;
  knowledgeUsed: string[];
  actions: TicketAction[];
  /** When it must be solved by, from the server; its clock stops once it is resolved or closed. */
  dueAt: string | null;
  /** The customer's name as written on the ticket. */
  customerName?: string;
  createdAt: string;
  updatedAt: string;
  resolvedAt?: string;
  closedReason?: string;
  conversationId: ID;
  handoff?: {
    requestedAt: string;
    reason: string;
    summary: string;
    previousActions: string[];
    suggestedNextAction: string;
    takenOverBy?: ID;
    takenOverAt?: string;
  };
}

// ---------------------------------------------------------------------------
// Memory
// ---------------------------------------------------------------------------

export type MemoryKind = "stable_fact" | "derived_insight" | "conversation" | "support";

export interface MemoryItem {
  id: ID;
  customerId: ID;
  kind: MemoryKind;
  label: string;
  value: string;
  confidence?: number;
  source: string;
  createdAt: string;
  status: "approved" | "pending" | "rejected";
}

// ---------------------------------------------------------------------------
// AI Agents / Tools
// ---------------------------------------------------------------------------

export type AgentType = "sales" | "support" | "qualification" | "analyst";

export interface AgentToolPermission {
  name: string;
  allowed: boolean;
  requiresApproval: boolean;
}

export interface AgentVersion {
  version: string;
  deployedAt: string;
  changeSummary: string;
  status: "current" | "previous" | "archived";
}

export interface Agent {
  id: ID;
  name: string;
  type: AgentType;
  status: "active" | "paused" | "training";
  model: string;
  version: string;
  purpose: string;
  instructions: string;
  knowledgeDocIds: ID[];
  tools: AgentToolPermission[];
  channels: ChannelType[];
  successRate: number;
  conversationsHandled: number;
  escalationRate: number;
  temperature: number;
  versions: AgentVersion[];
}

// ---------------------------------------------------------------------------
// Automation / Workflows
// ---------------------------------------------------------------------------

export type AutomationTriggerKind =
  | "new_lead"
  | "proposal_sent"
  | "deal_won"
  | "ticket_sla_breach"
  | "customer_at_risk"
  | "human_request"
  | "ticket_created";

export interface AutomationRun {
  id: ID;
  automationId: ID;
  customerId: ID;
  startedAt: string;
  status: "success" | "failed" | "running" | "waiting";
  currentStep: string;
  log: { step: string; at: string; result: "ok" | "failed" | "waiting" }[];
}

export interface Automation {
  id: ID;
  name: string;
  description: string;
  trigger: AutomationTriggerKind;
  status: "active" | "disabled" | "draft";
  runs30d: number;
  successRate: number;
  lastRunAt?: string;
  createdAt: string;
  nodes: WorkflowNodeData[];
}

export type WorkflowNodeKind =
  | "trigger"
  | "condition"
  | "ai_decision"
  | "action"
  | "wait"
  | "branch";

export interface WorkflowNodeData {
  id: string;
  kind: WorkflowNodeKind;
  label: string;
  detail?: string;
  x: number;
  y: number;
  branchLabels?: string[];
}

export interface WorkflowEdgeData {
  id: string;
  source: string;
  target: string;
  label?: string;
}

export type BusinessWorkflowStatus = "draft" | "on" | "off" | "error";

export interface BusinessWorkflowStep {
  id: ID;
  type: string;
  module?: string;
  action?: string;
  title: string;
  note?: string;
  disabled?: boolean;
  config: Record<string, unknown>;
  branches?: Record<string, BusinessWorkflowStep[]>;
}

export interface BusinessWorkflowDefinition {
  id: ID;
  name: string;
  description: string;
  folderId?: ID | null;
  ownerId?: ID | null;
  scope: "business";
  status: BusinessWorkflowStatus;
  liveVersion?: number | null;
  draftVersion?: number | null;
  trigger: Record<string, unknown>;
  steps: BusinessWorkflowStep[];
  goal?: Record<string, unknown>;
  settings: Record<string, unknown>;
  modulesUsed: string[];
  createdBy?: ID | null;
  updatedBy?: ID | null;
  createdAt?: string | null;
  updatedAt?: string | null;
}

export interface BusinessWorkflowRun {
  id: ID;
  workflowId: ID;
  version?: number | null;
  recordRef?: Record<string, unknown> | null;
  status: string;
  currentStepId?: ID | null;
  startedAt?: string | null;
  endedAt?: string | null;
  steps: Array<Record<string, unknown>>;
  result?: { error?: { code?: string; message?: string } } & Record<string, unknown>;
}

export interface BusinessAutomationCatalog {
  modules: Array<{ id: string; label: string; connected: boolean }>;
  triggers: Array<Record<string, unknown>>;
  actions: Array<Record<string, unknown>>;
}

// ---------------------------------------------------------------------------
// Approvals
// ---------------------------------------------------------------------------

export type ApprovalRisk = "low" | "medium" | "high";

export interface Approval {
  id: ID;
  customerId: ID;
  actionLabel: string;
  actionKind:
    | "discount"
    | "refund"
    | "contract_action"
    | "sensitive_message"
    | "deal_stage"
    | "deletion";
  risk: ApprovalRisk;
  requestedById: ID;
  requestedByType: "ai" | "human";
  requestedAt: string;
  status: "pending" | "approved" | "rejected";
  decidedById?: ID;
  decidedAt?: string;
  reasoning: string;
  policy: string;
  relatedDealId?: ID;
  relatedConversationId?: ID;
  amount?: number;
  expectedImpact: string;
}

// ---------------------------------------------------------------------------
// Notifications
// ---------------------------------------------------------------------------

export type NotificationCategory =
  | "sales"
  | "support"
  | "ai"
  | "automation"
  | "system";

export interface AppNotification {
  id: ID;
  category: NotificationCategory;
  title: string;
  description: string;
  createdAt: string;
  read: boolean;
  href?: string;
  priority: "normal" | "high";
}

// ---------------------------------------------------------------------------
// Audit
// ---------------------------------------------------------------------------

export interface AuditEvent {
  id: ID;
  at: string;
  actor: ActivityActor;
  action: string; // e.g. "send_email", "approve_discount"
  customerId?: ID;
  objectLabel: string;
  objectKind: "lead" | "deal" | "ticket" | "conversation" | "approval" | "knowledge" | "agent";
  result: "success" | "failed" | "denied";
  reason?: string;
  policy?: string;
  approvalRequired: boolean;
}

// ---------------------------------------------------------------------------
// Evaluation
// ---------------------------------------------------------------------------

export interface EvaluationRun {
  id: ID;
  agentId: ID;
  runAt: string;
  datasetName: string;
  accuracy: number;
  groundedness: number;
  toolSuccess: number;
  escalationQuality: number;
  policyCompliance: number;
  verdict: "pass" | "regression" | "warning";
  comparedToVersion?: string;
}

// ---------------------------------------------------------------------------
// Usage / Cost
// ---------------------------------------------------------------------------

export interface UsageRecord {
  id: ID;
  date: string;
  tenantId: ID;
  agentId?: ID;
  model: string;
  category: "llm" | "embedding" | "voice" | "whatsapp" | "email";
  cost: number;
  units: number;
}

// ---------------------------------------------------------------------------
// Integrations
// ---------------------------------------------------------------------------

export interface Integration {
  id: ID;
  name: string;
  category: "communication" | "crm" | "calendar" | "commerce" | "productivity" | "helpdesk" | "developer";
  description: string;
  status: "connected" | "available" | "error";
  connectedAccount?: string;
  lastSyncAt?: string;
  eventsSynced?: number;
  errorMessage?: string;
  /** For helpdesk/CRM sync tools: which way tickets/records flow. */
  syncDirection?: "import" | "two_way";
  fieldMapping?: FieldMapping[];
  /** For the platform REST API: masked scoped key shown with copy/regenerate. */
  apiKeyMasked?: string;
}

// ---------------------------------------------------------------------------
// Lead Sources & Ingestion
//
// SOURCE -> CONNECTOR/WEBHOOK -> RAW EVENT -> NORMALIZE -> IDENTITY/DEDUP -> PROFILE -> TIMELINE
//
// This is distinct from `Integration` (generic third-party app connections
// like Slack/Stripe/HubSpot): a LeadSourceConnection is specifically the
// *entry point* a business configures so that leads/contacts from that
// channel flow into Janus in the first place.
// ---------------------------------------------------------------------------

export type LeadSourceConnectionKind = "embed" | "webhook" | "oauth" | "api_key" | "csv" | "pull";

export interface FieldMapping {
  rawField: string;
  mapsTo: string;
}

export interface LeadSourceConnection {
  id: ID;
  source: LeadSource;
  name: string;
  description: string;
  connectionKind: LeadSourceConnectionKind;
  status: "connected" | "available" | "error" | "coming_soon";
  connectedAccount?: string;
  webhookUrl?: string;
  signingSecret?: string;
  apiKeyMasked?: string;
  embedSnippet?: string;
  fieldMapping?: FieldMapping[];
  preset?: string;
  /** Pull sources only; defaults to five minutes. */
  syncInterval?: "5m" | "15m" | "1h" | "24h";
  lastSyncAt?: string;
  leadsCaptured30d?: number;
  lastEventAt?: string;
  errorMessage?: string;
}

export type IngestionResult = "new_profile" | "merged" | "duplicate_ignored" | "failed";

export interface IngestionEvent {
  id: ID;
  sourceId: ID;
  source: LeadSource;
  receivedAt: string;
  rawPreview: string;
  result: IngestionResult;
  customerId?: ID;
  leadId?: ID;
  reason: string;
}

// ---------------------------------------------------------------------------
// Analytics helper shapes
// ---------------------------------------------------------------------------

export interface FunnelStage {
  stage: string;
  count: number;
  value?: number;
  conversion?: number;
}

export interface TimeSeriesPoint {
  date: string;
  value: number;
  label?: string;
}
