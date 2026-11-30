/** What the Sequences API returns (backend/janus_api/crm/sequences_schemas.py). */

export type SequenceStatus = "draft" | "active" | "paused" | "archived";
export type StepKind = "whatsapp" | "email" | "call" | "task";
export type EnrollmentStatus = "active" | "paused" | "completed" | "stopped" | "failed";

export interface StopRules {
  reply: boolean;
  meeting: boolean;
  dealWon: boolean;
  dealLost: boolean;
  stageChange: boolean;
  stages: string[];
}

export interface SequenceSettings {
  timezone: string;
  windowStart: string;
  windowEnd: string;
  days: number[];
  businessDaysOnly: boolean;
  stopOn: StopRules;
  whatsappNumberId: string | null;
  mailboxId: string | null;
}

export interface StepConfig {
  text: string;
  parameters: string[];
  subject: string;
  threaded: boolean;
  instructions: string;
  priority: "low" | "normal" | "high";
  dueInHours: number;
  waitForCompletion: boolean;
}

export interface SequenceStep {
  id: string;
  position: number;
  kind: StepKind;
  delayMinutes: number;
  delayLabel: string;
  templateId: string | null;
  templateName: string | null;
  templateStatus: string | null;
  templateCategory: string | null;
  config: StepConfig;
}

export interface SequenceCounts {
  enrolled: number;
  active: number;
  paused: number;
  completed: number;
  stopped: number;
  failed: number;
  replied: number;
  whatsappSent: number;
  emailSent: number;
  tasksCreated: number;
}

export interface SequenceListItem {
  id: string;
  name: string;
  description: string;
  status: SequenceStatus;
  visibility: "private" | "company";
  ownerId: string | null;
  ownerName: string | null;
  version: number;
  stepKinds: StepKind[];
  counts: SequenceCounts;
  canEdit: boolean;
  updatedAt: string;
}

export interface SequenceProblem {
  code: string;
  message: string;
  stepIndex: number | null;
}

export interface SequenceDetail extends SequenceListItem {
  settings: SequenceSettings;
  steps: SequenceStep[];
  problems: SequenceProblem[];
  enrolledOnOlderVersions: number;
  liveOnCurrentVersion: number;
  canEnroll: boolean;
  createdAt: string;
  archivedAt: string | null;
}

export interface TemplateOption {
  id: string;
  name: string;
  channel: "whatsapp" | "email";
  status: string;
  approved: boolean;
  category: string | null;
  language: string;
  subject: string;
  body: string;
  placeholders: string[];
  namedVariables: string[];
  costPerMessage: number | null;
  costCurrency: string | null;
}

export interface NumberOption {
  id: string;
  label: string;
  channel: "whatsapp" | "email";
  connected: boolean;
  isDefault: boolean;
}

export interface VariableOption {
  key: string;
  label: string;
  group: string;
  sample: string;
}

export interface SequenceOptions {
  templates: TemplateOption[];
  numbers: NumberOption[];
  variables: VariableOption[];
  stages: { key: string; label: string }[];
  defaults: SequenceSettings;
}

export interface StepPreview {
  kind: StepKind;
  mode: "template" | "text" | "email" | "task";
  subject: string;
  body: string;
  missing: string[];
  sample: boolean;
  leadName: string | null;
}

export interface EnrollResult {
  added: { leadId: string; name: string; enrollmentId: string; nextStepAt: string | null }[];
  skipped: { leadId: string; name: string; reason: string; message: string }[];
}

export interface Enrollment {
  id: string;
  sequenceId: string;
  sequenceName: string;
  leadId: string;
  leadName: string;
  company: string;
  contactId: string;
  ownerId: string | null;
  ownerName: string | null;
  status: EnrollmentStatus;
  stopReason: string | null;
  stopLabel: string | null;
  pauseReason: string | null;
  currentStep: number;
  stepsTotal: number;
  currentKind: StepKind | null;
  waitingOnTask: boolean;
  nextStepAt: string | null;
  lastStepAt: string | null;
  enrolledAt: string;
  completedAt: string | null;
  stoppedAt: string | null;
  source: string;
  version: number;
  canChange: boolean;
}

export interface EnrollmentPage {
  items: Enrollment[];
  nextAfterId: string | null;
  total: number;
}

export interface ReportStep {
  position: number;
  kind: StepKind;
  label: string;
  reached: number;
  sent: number;
  delivered: number;
  read: number;
  replied: number;
  failed: number;
  skipped: number;
  tasksCreated: number;
  tasksDone: number;
  /** Email steps with open and click tracking: sent tracked, opened (machines included), by a likely person, clicked. */
  tracked?: number;
  opened?: number;
  openedLikelyHuman?: number;
  clicked?: number;
  clickedLikelyHuman?: number;
}

export interface SequenceReport {
  counts: SequenceCounts;
  replyRate: number | null;
  stopReasons: { reason: string; label: string; count: number }[];
  steps: ReportStep[];
  channels: { channel: string; sent: number; replied: number; failed: number }[];
  olderVersions: number;
  fromDate: string | null;
  toDate: string | null;
}

export interface QueueItem {
  activityId: string;
  kind: "call" | "task";
  subject: string;
  instructions: string;
  priority: string;
  dueAt: string | null;
  overdue: boolean;
  sequenceId: string;
  sequenceName: string;
  enrollmentId: string;
  stepNumber: number;
  leadId: string | null;
  leadName: string;
  company: string;
  phone: string | null;
  contactId: string | null;
  doNotContact: boolean;
  assignedTo: string | null;
  assignedName: string | null;
}

/** A step as the builder edits it (sent to PUT /sequences/{id}/steps). */
export interface StepDraft {
  key: string;
  kind: StepKind;
  delayMinutes: number;
  templateId: string | null;
  config: StepConfig;
}
