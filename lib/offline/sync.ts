"use client";

import { api, APIError } from "@/lib/api/client";
import {
  alreadySaved, makeChange, mergeLead, MAX_NOTES, outcomeOf, pickLead, pickNote, pickTask, prune, recentLeads, recoverInterrupted, retryDelay, sendOrder,
  type OfflineLead, type OfflineNote, type OfflineTask, type QueueItem,
} from "./core";
import { addChange, readQueue, readRecord, readRecords, writeChange, writeRecords, deleteChange, wipeOffline, type ListsMeta } from "./store";

/**
 * Filling the offline copy while online, and sending changes made offline once Janus can be reached.
 * Everything here works on one scope (company + person); the caller passes the current one.
 */

let currentScope: string | null = null;
/** Set by the app (components/pwa/pwa-runtime.tsx) once the session is known; cleared on sign-out. */
export function setOfflineScope(scope: string | null) {
  currentScope = scope;
}
export function offlineScope() {
  return currentScope;
}

const REFRESH_EVERY_MS = 15 * 60_000;
const NOTES_STALE_MS = 6 * 3_600_000;
const OPENED_KEEP_MS = 14 * 86_400_000;

/** A few requests at a time, so filling the copy never floods the server. */
async function inBatches<T>(items: T[], size: number, run: (item: T) => Promise<void>) {
  for (let i = 0; i < items.length; i += size) await Promise.all(items.slice(i, i + size).map((item) => run(item).catch(() => undefined)));
}

/**
 * Refreshes today's tasks, recent leads and their latest notes for this scope, from what the API
 * returns to this person now (so their access rules decide what is kept). Skipped when refreshed in
 * the last 15 minutes, unless forced.
 */
export async function refreshOfflineLists(scope: string, who: Omit<ListsMeta, "updatedAt">, force = false): Promise<ListsMeta | null> {
  const meta = await readRecord<ListsMeta>(scope, "meta", "lists").catch(() => undefined);
  if (!force && meta && Date.now() - meta.updatedAt < REFRESH_EVERY_MS) return meta;
  const [overdue, today, mine] = await Promise.all([
    api<Record<string, unknown>[]>("/activities?scope=mine&bucket=overdue&limit=100"),
    api<Record<string, unknown>[]>("/activities?scope=mine&bucket=today&limit=100"),
    api<Record<string, unknown>[]>("/leads?owner=me&sort=last_activity&limit=100"),
  ]);
  if (currentScope !== scope) return null; // signed out or switched while this ran
  const tasks = [...overdue, ...today].map(pickTask).filter((task): task is OfflineTask => task !== null);
  await writeRecords(scope, "task", tasks.map((task) => ({ id: task.id, data: task })), true);

  const before = new Map((await readRecords<OfflineLead>(scope, "lead")).map((lead) => [lead.id, lead]));
  const assigned = mine.map(pickLead).filter((lead): lead is OfflineLead => lead !== null).map((lead) => mergeLead(lead, before.get(lead.id)));
  const assignedIds = new Set(assigned.map((lead) => lead.id));
  // Leads opened here but not this person's own: checked again with the server (it may no longer
  // show them), the 20 most recent only; older or refused ones are dropped.
  const opened = [...before.values()].filter((lead) => lead.openedAt && Date.now() - lead.openedAt < OPENED_KEEP_MS && !assignedIds.has(lead.id)).sort((a, b) => (b.openedAt ?? 0) - (a.openedAt ?? 0)).slice(0, 20);
  const stillVisible: OfflineLead[] = [];
  await inBatches(opened, 4, async (lead) => {
    const fresh = pickLead(await api<Record<string, unknown>>(`/leads/${encodeURIComponent(lead.id)}`));
    if (fresh) stillVisible.push(mergeLead(fresh, lead));
  });
  const openedAssigned = assigned.filter((lead) => lead.openedAt);
  const kept = recentLeads([...stillVisible, ...openedAssigned], assigned);
  // Latest notes for the first 25 whose notes are missing or old.
  await inBatches(kept.slice(0, 25).filter((lead) => !lead.notesAt || Date.now() - lead.notesAt > NOTES_STALE_MS), 4, async (lead) => {
    const notes = await api<Record<string, unknown>[]>(`/leads/${encodeURIComponent(lead.id)}/notes?limit=${MAX_NOTES}`);
    lead.notes = notes.map(pickNote).filter((note): note is OfflineNote => note !== null).slice(0, MAX_NOTES);
    lead.notesAt = Date.now();
  });
  if (currentScope !== scope) return null;
  await writeRecords(scope, "lead", kept.map((lead) => ({ id: lead.id, data: lead })), true);
  const next: ListsMeta = { ...who, updatedAt: Date.now() };
  await writeRecords(scope, "meta", [{ id: "lists", data: next }]);
  return next;
}

/** Keeps a lead this person just opened in Janus, with its latest notes, for offline use. */
export async function rememberOpenedLead(lead: object, notes?: object[]) {
  const scope = currentScope;
  if (!scope) return;
  const picked = pickLead(lead as Record<string, unknown>);
  if (!picked) return;
  try {
    const before = await readRecord<OfflineLead>(scope, "lead", picked.id);
    const fresh: OfflineLead = { ...mergeLead(picked, before), openedAt: Date.now() };
    if (notes) {
      fresh.notes = (notes as Record<string, unknown>[]).map(pickNote).filter((note): note is OfflineNote => note !== null).slice(0, MAX_NOTES);
      fresh.notesAt = Date.now();
    }
    if (currentScope === scope) await writeRecords(scope, "lead", [{ id: fresh.id, data: fresh }]);
  } catch {
    /* no IndexedDB (private mode): offline lists are simply unavailable */
  }
}

export type QueueRequest = Parameters<typeof makeChange>[3];

/**
 * Queues a change made in the offline lists and tries to send it straight away. The key is the
 * change's, made when the person started it: queuing the same key again (a double tap) adds nothing.
 */
export async function queueChange(scope: string, change: QueueRequest, key: string = crypto.randomUUID()) {
  await addChange(makeChange(scope, key, Date.now(), change));
  void askForBackgroundSync();
  if (navigator.onLine) void syncChanges(scope, { now: true });
  return key;
}

/** Background sync where the browser has it (Chrome, Edge, Android); elsewhere sending waits for the app to be open and online. */
async function askForBackgroundSync() {
  try {
    const registration = await navigator.serviceWorker?.ready;
    const sync = (registration as ServiceWorkerRegistration & { sync?: { register(tag: string): Promise<void> } } | undefined)?.sync;
    await sync?.register("janus-offline-queue");
  } catch {
    /* not supported: the app sends on reconnect and on focus instead */
  }
}

export interface SyncResult {
  sent: number;
  needsYou: number;
  signedOut: boolean;
}

function failure(error: unknown): { status: number; code: string; message: string } {
  if (error instanceof APIError) return { status: error.status, code: error.code, message: error.message };
  return { status: 0, code: "network", message: "" };
}

/**
 * Sends this scope's waiting changes, oldest first, one tab at a time (a Web Lock), each with its
 * Idempotency-Key. A note or call log whose answer was lost is looked for on the server before it is
 * sent again. Stops at the first network failure; an expired session wipes the copy. `now` skips the
 * wait between retries (back online, the app in front again, "Send now").
 */
export async function syncChanges(scope: string, options: { now?: boolean } = {}): Promise<SyncResult> {
  const result: SyncResult = { sent: 0, needsYou: 0, signedOut: false };
  const run = async () => {
    const now = Date.now();
    const items = await readQueue(scope);
    const kept = new Set(prune(items, now));
    for (const old of items.filter((item) => !kept.has(item))) await deleteChange(old.key);
    const ready = sendOrder(items.map((item) => recoverInterrupted(item, now)), scope);
    for (let item of ready) {
      if (currentScope !== scope) return;
      if (!options.now && item.status === "waiting" && item.attempts > 0 && now - (item.triedAt ?? 0) < retryDelay(item.attempts)) continue;
      if (item.status === "unsure") {
        const found = await lookForEarlierSend(item);
        if (found === null) return; // still offline
        if (found) {
          await writeChange({ ...item, status: "synced", syncedAt: Date.now(), problem: undefined });
          result.sent += 1;
          continue;
        }
        item = { ...item, status: "waiting" };
      }
      const sending: QueueItem = { ...item, status: "sending", triedAt: Date.now(), attempts: item.attempts + 1 };
      await writeChange(sending);
      let status = 200;
      let code = "";
      let words = "";
      try {
        await api(sending.request.path, { method: sending.request.method, body: JSON.stringify(sending.request.body), headers: { "Idempotency-Key": sending.key } });
      } catch (error) {
        ({ status, code, message: words } = failure(error));
      }
      const outcome = outcomeOf(sending, status, code, words);
      if (outcome.next === "synced") {
        await writeChange({ ...sending, status: "synced", syncedAt: Date.now(), problem: undefined });
        result.sent += 1;
      } else if (outcome.next === "needs-you") {
        await writeChange({ ...sending, status: "needs-you", problem: { message: outcome.message, code: outcome.code } });
        result.needsYou += 1;
      } else if (outcome.next === "signed-out") {
        await writeChange({ ...sending, status: "waiting" });
        result.signedOut = true;
        return;
      } else {
        await writeChange({ ...sending, status: outcome.next === "unsure" ? "unsure" : "waiting" });
        if (status === 0) return; // offline again: try later
      }
    }
  };
  try {
    if (navigator.locks) await navigator.locks.request("janus-offline-sync", { ifAvailable: true }, async (lock) => { if (lock) await run(); });
    else await run();
  } catch {
    /* IndexedDB unavailable: nothing was queued */
  }
  if (result.signedOut) {
    await wipeOffline();
    setOfflineScope(null);
  }
  return result;
}

/** true: the note or call is already in Janus; false: it is not; null: Janus cannot be reached. */
async function lookForEarlierSend(item: QueueItem): Promise<boolean | null> {
  if (!item.leadId) return false;
  try {
    const lead = encodeURIComponent(item.leadId);
    const records = item.kind === "add-note"
      ? await api<Array<{ body: string; createdAt: string }>>(`/leads/${lead}/notes?limit=50`)
      : await api<Array<{ kind: string; subject: string; description: string; createdAt: string }>>(`/activities?lead_id=${lead}&scope=all&bucket=done&limit=50`);
    return alreadySaved(item, records);
  } catch (error) {
    return failure(error).status === 0 ? null : false;
  }
}

/** Before signing out or switching company: a short last try to send what is waiting. */
export async function flushBeforeLeaving(timeoutMs = 4000) {
  const scope = currentScope;
  if (!scope || !navigator.onLine) return;
  await Promise.race([syncChanges(scope, { now: true }).catch(() => undefined), new Promise((resolve) => setTimeout(resolve, timeoutMs))]);
}

/** Deletes a change the rep chose to drop. */
export async function discardChange(key: string) {
  await deleteChange(key);
}

/** "Create anyway" after a duplicate warning: the same change, sent again past the check, with a new key. */
export async function resendAnyway(scope: string, item: QueueItem) {
  await deleteChange(item.key);
  const body = item.request.body as Record<string, string | boolean>;
  return queueChange(scope, { kind: "create-lead", skipDuplicateCheck: true, lead: { name: String(body.name ?? ""), phone: String(body.phone ?? ""), email: String(body.email ?? ""), company: String(body.company ?? ""), requirement: String(body.requirement ?? "") } });
}

/** "Try again" on a change that needed the rep (after they fixed access, say). */
export async function retryChange(scope: string, item: QueueItem) {
  await writeChange({ ...item, status: "waiting", attempts: 0, problem: undefined });
  if (navigator.onLine) void syncChanges(scope, { now: true });
}
