/**
 * Janus offline for salespeople: the pure rules, with no browser APIs, so they run under
 * `node --test` (lib/offline/core.test.mjs) and in the app alike. The IndexedDB copy lives in
 * ./store.ts, the sending in ./sync.ts; the service worker (public/sw.js) repeats the few send rules
 * it needs for background sync and says so there.
 */

/** Whose copy this is: one person in one company. Every record and queued change carries it. */
export function scopeKey(tenantId: unknown, userId: unknown): string | null {
  const tenant = String(tenantId ?? "").trim();
  const user = String(userId ?? "").trim();
  if (!/^\d{1,18}$/.test(tenant) || !/^\d{1,18}$/.test(user)) return null;
  return `t${tenant}:u${user}`;
}

export type RecordKind = "task" | "lead" | "detail" | "meta";

/** The IndexedDB key of one cached record: scope first, so nothing is read across people or companies. */
export function recordKey(scope: string, kind: RecordKind, id: string): string {
  return `${scope}|${kind}|${id}`;
}

/** Whether a stored key belongs to this person in this company (and nobody else). */
export function belongsTo(key: string, scope: string): boolean {
  return key.startsWith(`${scope}|`);
}

// --- What a rep sees offline ------------------------------------------------------------------

export interface OfflineTask {
  id: string;
  kind: string;
  subject: string;
  description: string;
  leadId: string | null;
  leadName: string | null;
  contactName: string | null;
  contactPhone: string | null;
  dueAt: string | null;
  allDay: boolean;
  priority: string;
}

export interface OfflineNote {
  id: string;
  body: string;
  author: string | null;
  createdAt: string;
}

export interface OfflineLead {
  id: string;
  /** The customer (contact) the lead is for: a logged call is filed against it. */
  customerId: string | null;
  contactName: string;
  phone: string | null;
  email: string | null;
  company: string;
  requirement: string;
  stage: string;
  ownerName: string | null;
  lastActivityAt: string;
  nextFollowUpOn: string | null;
  doNotContact: boolean;
  /** When this rep last opened it in Janus (ms), if they did. */
  openedAt?: number;
  /** The latest notes, newest first, when Janus has fetched them. */
  notes?: OfflineNote[];
  notesAt?: number;
}

const text = (value: unknown, max = 4000) => (typeof value === "string" ? value.slice(0, max) : "");
const textOrNull = (value: unknown, max = 400) => (typeof value === "string" && value ? value.slice(0, max) : null);
const id = (value: unknown) => (typeof value === "string" || typeof value === "number" ? String(value) : "");

/** Only the fields the offline lists show are kept: never the whole API answer. */
export function pickTask(row: Record<string, unknown>): OfflineTask | null {
  const taskId = id(row.id);
  if (!taskId) return null;
  return {
    id: taskId,
    kind: text(row.kind, 20) || "task",
    subject: text(row.subject, 500),
    description: text(row.description, 1000),
    leadId: id(row.leadId) || null,
    leadName: textOrNull(row.leadName),
    contactName: textOrNull(row.contactName),
    contactPhone: textOrNull(row.contactPhone, 64),
    dueAt: textOrNull(row.dueAt, 40),
    allDay: row.allDay === true,
    priority: text(row.priority, 20) || "normal",
  };
}

export function pickNote(row: Record<string, unknown>): OfflineNote | null {
  const noteId = id(row.id);
  if (!noteId) return null;
  return { id: noteId, body: text(row.body, 2000), author: textOrNull(row.author), createdAt: text(row.createdAt, 40) };
}

export function pickLead(row: Record<string, unknown>): OfflineLead | null {
  const leadId = id(row.id);
  if (!leadId) return null;
  return {
    id: leadId,
    customerId: id(row.customerId) || null,
    contactName: text(row.contactName, 160),
    phone: textOrNull(row.phone, 64),
    email: textOrNull(row.email, 320),
    company: text(row.company, 200),
    requirement: text(row.requirement, 4000),
    stage: text(row.stage, 40),
    ownerName: textOrNull(row.ownerName),
    lastActivityAt: text(row.lastActivityAt, 40),
    nextFollowUpOn: textOrNull(row.nextFollowUpOn, 20),
    doNotContact: row.doNotContact === true,
  };
}

export const MAX_LEADS = 100;
export const MAX_NOTES = 5;

/**
 * The leads kept offline: the ones this rep opened most recently first, then their own leads by
 * latest activity, at most 100. A lead that is no longer on the server's list for them and was not
 * opened recently drops out, so nothing lingers that the server would no longer show them.
 */
export function recentLeads(opened: OfflineLead[], assigned: OfflineLead[], limit = MAX_LEADS): OfflineLead[] {
  const seen = new Set<string>();
  const out: OfflineLead[] = [];
  const byOpened = [...opened].filter((lead) => lead.openedAt).sort((a, b) => (b.openedAt ?? 0) - (a.openedAt ?? 0));
  const byActivity = [...assigned].sort((a, b) => Date.parse(b.lastActivityAt || "0") - Date.parse(a.lastActivityAt || "0"));
  for (const lead of [...byOpened, ...byActivity]) {
    if (seen.has(lead.id) || out.length >= limit) continue;
    seen.add(lead.id);
    out.push(lead);
  }
  return out;
}

/** A fresh copy of a lead keeps what only the device knew: when it was opened, its notes. */
export function mergeLead(fresh: OfflineLead, before: OfflineLead | undefined): OfflineLead {
  if (!before) return fresh;
  return { ...fresh, openedAt: fresh.openedAt ?? before.openedAt, notes: fresh.notes ?? before.notes, notesAt: fresh.notesAt ?? before.notesAt };
}

// --- Changes made offline ---------------------------------------------------------------------

export type QueueKind = "complete-task" | "add-note" | "log-call" | "create-lead";
export type QueueStatus = "waiting" | "sending" | "unsure" | "needs-you" | "synced";

export interface QueueItem {
  /** The idempotency key: one per change, sent with it, and the item's key in IndexedDB. */
  key: string;
  scope: string;
  kind: QueueKind;
  /** What it is about, in words, for the list ("Call Ramesh Sharma", "New lead: Priya"). */
  label: string;
  leadId?: string;
  taskId?: string;
  request: { method: "POST"; path: string; body: Record<string, unknown> };
  status: QueueStatus;
  createdAt: number;
  attempts: number;
  /** When the last try started (ms); a "sending" item older than this by far was interrupted. */
  triedAt?: number;
  /** The server's plain answer when it needs the rep: a duplicate lead, a task no longer theirs. */
  problem?: { message: string; code: string };
  syncedAt?: number;
}

export interface NewLeadInput {
  name: string;
  phone: string;
  email: string;
  company: string;
  requirement: string;
}

export type CallOutcome = "connected" | "no_answer" | "busy" | "switched_off" | "call_back_later" | "interested";

/** Builds a queued change. `key` comes from the caller (crypto.randomUUID in the app). */
export function makeChange(
  scope: string,
  key: string,
  now: number,
  change:
    | { kind: "complete-task"; task: Pick<OfflineTask, "id" | "subject">; note?: string }
    | { kind: "add-note"; lead: Pick<OfflineLead, "id" | "contactName">; body: string }
    | { kind: "log-call"; lead: Pick<OfflineLead, "id" | "contactName" | "customerId">; outcome: CallOutcome; note: string }
    | { kind: "create-lead"; lead: NewLeadInput; skipDuplicateCheck?: boolean },
): QueueItem {
  const base = { key, scope, status: "waiting" as const, createdAt: now, attempts: 0 };
  switch (change.kind) {
    case "complete-task":
      return {
        ...base, kind: "complete-task", taskId: change.task.id, label: `Done: ${change.task.subject || "task"}`,
        request: { method: "POST", path: `/activities/${encodeURIComponent(change.task.id)}/complete`, body: change.note?.trim() ? { note: change.note.trim().slice(0, 5000) } : {} },
      };
    case "add-note":
      return {
        ...base, kind: "add-note", leadId: change.lead.id, label: `Note on ${change.lead.contactName || "lead"}`,
        request: { method: "POST", path: `/leads/${encodeURIComponent(change.lead.id)}/notes`, body: { body: change.body.trim().slice(0, 2000) } },
      };
    case "log-call":
      return {
        ...base, kind: "log-call", leadId: change.lead.id, label: `Call with ${change.lead.contactName || "lead"}`,
        request: {
          method: "POST", path: "/activities",
          body: { kind: "call", subject: `Call with ${change.lead.contactName || "lead"}`.slice(0, 500), description: change.note.trim().slice(0, 5000), leadId: change.lead.id, ...(change.lead.customerId ? { contactId: change.lead.customerId } : {}), outcome: change.outcome, done: true },
        },
      };
    case "create-lead": {
      const lead = change.lead;
      return {
        ...base, kind: "create-lead", label: `New lead: ${lead.name.trim() || lead.phone.trim() || lead.email.trim()}`,
        request: {
          method: "POST", path: "/leads",
          body: { name: lead.name.trim(), phone: lead.phone.trim(), email: lead.email.trim(), company: lead.company.trim(), requirement: lead.requirement.trim(), skipDuplicateCheck: change.skipDuplicateCheck === true },
        },
      };
    }
  }
}

/** What the form needs before a change can be queued; an empty list means it can be. */
export function changeProblems(change: { kind: QueueKind; body?: string; lead?: NewLeadInput }): string[] {
  if (change.kind === "add-note" && (change.body ?? "").trim().length < 2) return ["Write at least two characters."];
  if (change.kind === "create-lead") {
    const lead = change.lead;
    if (!lead || (!lead.phone.trim() && !lead.email.trim())) return ["Add a phone number or an email so the lead can be reached."];
    if (lead.email.trim() && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(lead.email.trim())) return ["That email does not look right."];
  }
  return [];
}

/**
 * Changes whose repeat cannot make a second record: the server keys a new lead on the
 * Idempotency-Key, and completing a task twice is refused as "already completed". A note or a call
 * log has no such key on the server, so a send whose answer was lost is checked before sending again.
 */
export function safeToResend(kind: QueueKind): boolean {
  return kind === "create-lead" || kind === "complete-task";
}

export type Outcome =
  | { next: "synced" }
  | { next: "needs-you"; message: string; code: string }
  | { next: "retry" }
  | { next: "unsure" }
  | { next: "signed-out" };

/**
 * What one send's answer means for the change. `status` 0 is a network failure: the request may or
 * may not have reached Janus.
 */
export function outcomeOf(item: Pick<QueueItem, "kind">, status: number, code = "", message = ""): Outcome {
  if (status >= 200 && status < 300) return { next: "synced" };
  if (status === 0) return safeToResend(item.kind) ? { next: "retry" } : { next: "unsure" };
  if (status === 401) return { next: "signed-out" };
  // Someone (or this rep, in another tab) already completed it: the end state is what they wanted.
  if (status === 409 && item.kind === "complete-task" && code === "already_completed") return { next: "synced" };
  if (status === 408 || status === 425 || status === 429 || status >= 500) return { next: "retry" };
  const plain = message || PLAIN[status] || "Janus could not save this change.";
  return { next: "needs-you", message: plain, code: code || `http_${status}` };
}

const PLAIN: Record<number, string> = {
  400: "Janus could not read this change.",
  403: "You no longer have access to this record.",
  404: "This record is no longer there, or no longer yours.",
  409: "This clashes with something already in Janus.",
  422: "Something in this change is not valid.",
};

/** A send interrupted mid-way (the tab closed) is retried, or checked first when a repeat could duplicate. */
export function recoverInterrupted(item: QueueItem, now: number, staleMs = 120_000): QueueItem {
  if (item.status !== "sending" || now - (item.triedAt ?? 0) < staleMs) return item;
  return { ...item, status: safeToResend(item.kind) ? "waiting" : "unsure" };
}

/** Waiting time before the next try, growing with each failure, at most five minutes. */
export function retryDelay(attempts: number): number {
  return Math.min(300_000, 2_000 * 2 ** Math.max(0, attempts - 1));
}

/** Sent in the order they were made: a note is never sent before the change it follows. */
export function sendOrder(items: QueueItem[], scope: string): QueueItem[] {
  return items.filter((item) => item.scope === scope && (item.status === "waiting" || item.status === "unsure")).sort((a, b) => a.createdAt - b.createdAt || a.key.localeCompare(b.key));
}

/**
 * Whether a note or call log whose answer was lost did reach Janus: a record with the same words,
 * made no earlier than a minute before the change was queued.
 */
export function alreadySaved(item: QueueItem, records: Array<{ body?: string; subject?: string; description?: string; kind?: string; createdAt: string }>): boolean {
  const since = item.createdAt - 60_000;
  const body = item.request.body;
  return records.some((record) => {
    if (Date.parse(record.createdAt) < since) return false;
    if (item.kind === "add-note") return (record.body ?? "").trim() === String(body.body ?? "").trim();
    if (item.kind === "log-call") return record.kind === "call" && (record.subject ?? "") === body.subject && (record.description ?? "").trim() === String(body.description ?? "").trim();
    return false;
  });
}

/** Tasks still to show: one marked done here, while it waits to sync, shows as done. */
export function pendingDone(items: QueueItem[], scope: string): Set<string> {
  return new Set(items.filter((item) => item.scope === scope && item.kind === "complete-task" && item.status !== "needs-you" && item.taskId).map((item) => item.taskId as string));
}

/** Synced changes are kept a day to show "Synced", then dropped. */
export function prune(items: QueueItem[], now: number, keepMs = 86_400_000): QueueItem[] {
  return items.filter((item) => item.status !== "synced" || now - (item.syncedAt ?? 0) < keepMs);
}

// --- Words and links ---------------------------------------------------------------------------

/** "10:42" today, "Yesterday 18:05", or "28 Nov 18:05": when the offline copy was last refreshed. */
export function updatedWords(at: number, now: number, timeZone = "Asia/Kolkata"): string {
  const day = (ms: number) => new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" }).format(ms);
  const time = new Intl.DateTimeFormat("en-IN", { timeZone, hour: "2-digit", minute: "2-digit", hour12: false }).format(at);
  if (day(at) === day(now)) return time;
  if (day(at) === day(now - 86_400_000)) return `Yesterday ${time}`;
  const date = new Intl.DateTimeFormat("en-IN", { timeZone, day: "numeric", month: "short" }).format(at);
  return `${date} ${time}`;
}

/** Digits with a leading + for a tel: link; a 10-digit Indian mobile gets +91. Null when unusable. */
export function dialable(phone: string | null | undefined): string | null {
  if (!phone) return null;
  const trimmed = phone.trim();
  const digits = trimmed.replace(/\D/g, "");
  if (digits.length < 6 || digits.length > 15) return null;
  if (trimmed.startsWith("+")) return `+${digits}`;
  if (digits.length === 10 && /^[6-9]/.test(digits)) return `+91${digits}`;
  if (digits.length === 11 && digits.startsWith("0")) return `+91${digits.slice(1)}`;
  if (digits.length === 12 && digits.startsWith("91")) return `+${digits}`;
  return digits;
}

export function telHref(phone: string | null | undefined): string | null {
  const number = dialable(phone);
  return number ? `tel:${number}` : null;
}

/** WhatsApp needs the full international number without the +; a local number without a country cannot be used. */
export function whatsappHref(phone: string | null | undefined): string | null {
  const number = dialable(phone);
  return number && number.startsWith("+") ? `https://wa.me/${number.slice(1)}` : null;
}

/** A remembered start page is followed only when it is a path inside Janus. */
export function safeHome(value: string | null | undefined, fallback = "/leads"): string {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.includes("\\") || value.length > 300) return fallback;
  return value;
}

/** Whether a person has an offline copy to keep: today's tasks and leads are CRM lists, which need
 * leads:read_own (the server refuses them otherwise). */
export function keepsOfflineLists(permissions: string[]) {
  return permissions.includes("*") || permissions.includes("leads:read_own");
}
