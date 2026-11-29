import { CheckSquare, Mail, MessageCircle, Phone, type LucideIcon } from "lucide-react";
import type { EnrollmentStatus, SequenceStatus, SequenceStep, StepConfig, StepDraft, StepKind } from "@/lib/api/sequences-types";

type Tone = "neutral" | "accent" | "success" | "warning" | "danger" | "info";

export const KIND: Record<StepKind, { label: string; icon: LucideIcon; tone: string }> = {
  whatsapp: { label: "WhatsApp", icon: MessageCircle, tone: "text-emerald-700 dark:text-emerald-400" },
  email: { label: "Email", icon: Mail, tone: "text-sky-700 dark:text-sky-400" },
  call: { label: "Call", icon: Phone, tone: "text-amber-700 dark:text-amber-400" },
  task: { label: "Task", icon: CheckSquare, tone: "text-violet-700 dark:text-violet-400" },
};

export const SEQUENCE_STATUS: Record<SequenceStatus, { label: string; tone: Tone }> = {
  draft: { label: "Draft", tone: "neutral" },
  active: { label: "Active", tone: "success" },
  paused: { label: "Paused", tone: "warning" },
  archived: { label: "Archived", tone: "neutral" },
};

export const ENROLLMENT_STATUS: Record<EnrollmentStatus, { label: string; tone: Tone }> = {
  active: { label: "Running", tone: "success" },
  paused: { label: "Paused", tone: "warning" },
  completed: { label: "Finished", tone: "info" },
  stopped: { label: "Stopped", tone: "neutral" },
  failed: { label: "Could not continue", tone: "danger" },
};

export const PAUSE_WORDS: Record<string, string> = {
  manual: "Paused by a person",
  template_unavailable: "The WhatsApp template is no longer approved",
  whatsapp_not_ready: "The WhatsApp number is not connected",
  mailbox_not_ready: "The mailbox is not connected",
  whatsapp_not_connected: "No WhatsApp number is connected",
  email_not_connected: "No mailbox is connected",
  provider_unsupported: "This number cannot send this kind of message",
};

export const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export const IST_ZONE = "Asia/Kolkata";

export function formatWhen(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  const today = new Date();
  const fmt = (options: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat("en-IN", { timeZone: IST_ZONE, ...options }).format(date);
  const sameDay = fmt({ year: "numeric", month: "2-digit", day: "2-digit" }) === new Intl.DateTimeFormat("en-IN", { timeZone: IST_ZONE, year: "numeric", month: "2-digit", day: "2-digit" }).format(today);
  const time = fmt({ hour: "numeric", minute: "2-digit", hour12: true });
  return sameDay ? `Today ${time}` : `${fmt({ weekday: "short", day: "numeric", month: "short" })}, ${time}`;
}

export function splitDelay(minutes: number): { days: number; hours: number } {
  return { days: Math.floor(minutes / 1440), hours: Math.floor((minutes % 1440) / 60) };
}

export function describeDelay(minutes: number, businessDays: boolean): string {
  const { days, hours } = splitDelay(minutes);
  if (!days && !hours) return "Right away";
  const parts = [];
  if (days) parts.push(`${days} ${businessDays ? "working " : ""}day${days === 1 ? "" : "s"}`);
  if (hours) parts.push(`${hours} hour${hours === 1 ? "" : "s"}`);
  return `After ${parts.join(" ")}`;
}

export const emptyConfig = (kind: StepKind): StepConfig => ({
  text: "",
  parameters: [],
  subject: kind === "call" ? "Call {{contact.first_name}}" : kind === "task" ? "" : "",
  threaded: true,
  instructions: "",
  priority: "normal",
  dueInHours: 4,
  waitForCompletion: true,
});

let draftKeys = 0;
export const draftKey = () => `d${++draftKeys}`;

export function toDraft(step: SequenceStep): StepDraft {
  return { key: draftKey(), kind: step.kind, delayMinutes: step.delayMinutes, templateId: step.templateId, config: { ...emptyConfig(step.kind), ...step.config } };
}

export function newDraft(kind: StepKind, first: boolean): StepDraft {
  return { key: draftKey(), kind, delayMinutes: first ? 0 : 1440, templateId: null, config: emptyConfig(kind) };
}

/** What PUT /sequences/{id}/steps takes: only the fields that matter for each kind. */
export function stepPayload(step: StepDraft) {
  const c = step.config;
  const config =
    step.kind === "whatsapp"
      ? { text: c.text, parameters: c.parameters }
      : step.kind === "email"
        ? { subject: c.subject, threaded: c.threaded }
        : { subject: c.subject, instructions: c.instructions, priority: c.priority, dueInHours: c.dueInHours, waitForCompletion: c.waitForCompletion };
  return { kind: step.kind, delayMinutes: step.delayMinutes, templateId: step.kind === "call" || step.kind === "task" ? null : step.templateId, config };
}

export function sameSteps(a: StepDraft[], b: StepDraft[]): boolean {
  return JSON.stringify(a.map(stepPayload)) === JSON.stringify(b.map(stepPayload));
}

export const percent = (part: number, whole: number) => (whole ? `${Math.round((part / whole) * 100)}%` : "—");
