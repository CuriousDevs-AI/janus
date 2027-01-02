"use client";

import * as React from "react";
import { toast } from "sonner";
import { create, type StoreApi, type UseBoundStore } from "zustand";
import { api, APIError, message as errorText } from "@/lib/api/client";
import { dropUnknownHr, hrSaved, hrSession, keepHrEdits, markHrSaved, otherHrEdits, readUnknownHr, setHrAside, takeHrBack, trackHrSave, unknownHr } from "@/lib/stores/hr-browser";
import { useHrCareerStore } from "@/lib/stores/hr-career-store";
import { useHrDocumentStore } from "@/lib/stores/hr-document-store";
import { useHrImportStore } from "@/lib/stores/hr-import-store";
import { useHrLifecycleStore } from "@/lib/stores/hr-lifecycle-store";
import { useHrOperationsStore } from "@/lib/stores/hr-operations-store";
import { useHrOrgStore } from "@/lib/stores/hr-org-store";
import { useHrPeopleStore } from "@/lib/stores/hr-people-store";
import { canonical, mergeCopies } from "@/lib/stores/merge-copies";
import { explain, noteDone, type Said, takeBackDone, tellWaiting, unreachable } from "@/lib/stores/workspace-storage";

/**
 * HR records live on the server (/v1/hr/records), which decides what each person may see and
 * change. The HR screens keep using their stores; this loads the server's records into them and
 * sends each change the screens make back, one record at a time.
 *
 * A store field is one of three shapes: a list of records with ids, a map from a key to a value
 * (each entry one record), or a single setting (one record for the whole field). The first time
 * an HR admin opens HR, any kind the server does not have yet is uploaded from their browser, so
 * nothing entered before the move is lost. Only this company's: see hr-browser.ts.
 *
 * A change is kept in the browser until the server has taken or refused it, and stays on screen
 * meanwhile: reading the records again puts it back on top, and sends it when it never got there.
 */

type Store = UseBoundStore<StoreApi<object>>;
interface Binding { kind: string; store: Store; field: string; shape: "list" | "map" | "setting" }
type Item = Record<string, unknown> & { id: string };
interface ServerRecord { kind: string; key: string; version: number; data: Item }
interface Records { me: string | null; admin: boolean; seeded: boolean; records: Record<string, ServerRecord[]> }

const people = useHrPeopleStore as unknown as Store;
const operations = useHrOperationsStore as unknown as Store;
const documents = useHrDocumentStore as unknown as Store;
const org = useHrOrgStore as unknown as Store;
const lifecycle = useHrLifecycleStore as unknown as Store;
const imports = useHrImportStore as unknown as Store;
const career = useHrCareerStore as unknown as Store;

const BINDINGS: Binding[] = [
  { kind: "employee", store: people, field: "employees", shape: "list" },
  { kind: "leave", store: people, field: "leaveRequests", shape: "list" },
  { kind: "attendance", store: people, field: "attendance", shape: "list" },
  // About one person: they, their manager and HR see it; the server decides who changes what.
  { kind: "document", store: people, field: "documents", shape: "list" },
  { kind: "onboarding", store: people, field: "onboardingTasks", shape: "list" },
  { kind: "expense", store: people, field: "expenseClaims", shape: "list" },
  { kind: "expense_evidence", store: operations, field: "evidence", shape: "map" },
  { kind: "review", store: operations, field: "reviews", shape: "list" },
  { kind: "regularisation", store: operations, field: "regularisations", shape: "list" },
  { kind: "policy_question", store: operations, field: "policyQuestions", shape: "list" },
  { kind: "letter", store: operations, field: "letterRequests", shape: "list" },
  { kind: "leave_adjustment", store: operations, field: "leaveAdjustments", shape: "list" },
  { kind: "document_extra", store: documents, field: "extras", shape: "map" },
  { kind: "acknowledgement", store: documents, field: "acknowledgements", shape: "map" },
  { kind: "exit", store: lifecycle, field: "exits", shape: "list" },
  { kind: "career", store: career, field: "changes", shape: "list" },
  { kind: "asset_request", store: operations, field: "assetRequests", shape: "list" },
  { kind: "training", store: operations, field: "trainings", shape: "list" },
  { kind: "shift_swap", store: operations, field: "shiftSwaps", shape: "list" },
  // About one person, and only theirs and HR's.
  { kind: "loan", store: operations, field: "loans", shape: "list" },
  { kind: "tax_declaration", store: operations, field: "taxDeclarations", shape: "list" },
  // HR's own work: only HR sees it.
  { kind: "candidate", store: people, field: "candidates", shape: "list" },
  { kind: "payroll_issue", store: people, field: "payrollIssues", shape: "list" },
  { kind: "whatsapp", store: people, field: "whatsAppActions", shape: "list" },
  { kind: "signature", store: people, field: "signatureAudits", shape: "list" },
  { kind: "compliance", store: people, field: "complianceItems", shape: "list" },
  { kind: "audit", store: operations, field: "audit", shape: "list" },
  { kind: "filing", store: operations, field: "filingReferences", shape: "map" },
  { kind: "candidate_detail", store: lifecycle, field: "candidateDetails", shape: "map" },
  { kind: "onboarding_note", store: lifecycle, field: "onboardingNotes", shape: "map" },
  { kind: "exit_interview", store: lifecycle, field: "exitInterviews", shape: "map" },
  { kind: "import", store: imports, field: "batches", shape: "list" },
  { kind: "training_program", store: operations, field: "trainingPrograms", shape: "list" },
  { kind: "roster", store: operations, field: "roster", shape: "list" },
  // Payroll months: everyone sees which months are final, only HR the totals. They move by
  // payroll's own steps on the server (lib/hr/payroll-api.ts), so nothing here saves one.
  { kind: "payroll_run", store: people, field: "payrollRuns", shape: "list" },
  // Company-wide HR settings everyone reads.
  { kind: "config", store: operations, field: "settings", shape: "setting" },
  { kind: "config", store: operations, field: "customHolidays", shape: "setting" },
  { kind: "config", store: operations, field: "removedHolidays", shape: "setting" },
  { kind: "config", store: operations, field: "shifts", shape: "setting" },
  { kind: "config", store: documents, field: "policies", shape: "setting" },
  { kind: "config", store: org, field: "departments", shape: "setting" },
  { kind: "config", store: org, field: "roles", shape: "setting" },
  { kind: "config", store: org, field: "assignments", shape: "setting" },
];
/** What a person who is not HR may send; the server checks each field again. */
const SELF_SERVICE = new Set(["leave", "attendance", "audit", "document", "onboarding", "expense", "expense_evidence", "review", "regularisation", "policy_question", "letter", "document_extra", "acknowledgement", "career", "loan", "asset_request", "training", "shift_swap", "tax_declaration"]);
const READ_ONLY = "payroll_run";
/**
 * Entries that hang off another record (a claim's receipt, a document's extras). The server finds
 * their owner through that record, so they wait in its queue until it has been saved.
 */
const PARENT_KIND: Record<string, string> = { expense_evidence: "expense", document_extra: "document" };
/** What they may withdraw (delete) while it waits. */
const WITHDRAWABLE = new Set(["regularisation", "loan", "asset_request", "shift_swap"]);
const REFRESH_MS = 60_000;
/** How soon to ask again while Janus does not answer and a change waits. */
const RETRY_MS = 15_000;

const STORE_NAMES = new Map<Store, string>([[people, "people"], [operations, "operations"], [documents, "documents"], [org, "org"], [lifecycle, "lifecycle"], [imports, "imports"], [career, "career"]]);
const settingKey = (binding: Binding) => `${STORE_NAMES.get(binding.store)}.${binding.field}`;
const owns = (binding: Binding, id: string) => binding.shape !== "setting" || id === settingKey(binding);

function toRecords(binding: Binding, value: unknown): Array<Record<string, unknown> & { id: string }> {
  if (binding.shape === "list") return ((value as Array<{ id: string }>) ?? []).filter((item) => item && typeof item.id === "string") as never;
  if (binding.shape === "map") return Object.entries((value as Record<string, unknown>) ?? {}).map(([id, entry]) => ({ id, value: entry }));
  return value === undefined ? [] : [{ id: settingKey(binding), value }];
}

function fromRecords(binding: Binding, records: ServerRecord[], current: unknown): unknown {
  // Newest month first, which the screens take as the current one.
  if (binding.kind === READ_ONLY) return records.map((record) => record.data).sort((a, b) => b.id.localeCompare(a.id));
  if (binding.shape === "list") return records.map((record) => record.data);
  if (binding.shape === "map") return Object.fromEntries(records.map((record) => [record.data.id, record.data.value]));
  // A setting the server does not have yet keeps this browser's default.
  const record = records.find((item) => item.key === settingKey(binding));
  return record ? record.data.value : current;
}

/** The server's version and copy of each record this browser has, by "kind:key"; no version until the server has been read. */
const known = new Map<string, { version: number | null; json: string }>();
/**
 * A change the server has not taken: the record, or null when removed, and the version it was made on.
 * `was` is that version's record, for the lists several people add to, or when its version is unknown.
 */
interface Edit { data: Item | null; version: number | null; was?: Item }
const pending = new Map<string, Edit>();
/** What to do once a waiting change has been taken after all. */
const onTaken = new Map<string, Array<() => void>>();
/** "<company>:<person>", once known. */
let owner = "";
void hrSession.then((who) => { owner = who; if (pending.size) keepPending(); });
let applying = false;
let admin = false;
let inFlight = 0;
/** Counts the changes the server took, so a read from before one is not shown. */
let taken = 0;
/** The first read is over, so the screens are open. */
let opened = false;
let retry: ReturnType<typeof setTimeout> | undefined;
/** This page has shown the server's records, so its copies come from there. */
let read = false;
/** Each record's latest save, true once the server has taken it. */
const queue = new Map<string, Promise<boolean>>();

/** Asks the server about HR records, saying which company and person this page is for: another tab may have moved the session. */
const hrApi = <T,>(path: string, init?: RequestInit) => hrRequest<T>(`records${path}`, init);

/** Any HR request of this page's company and person (payroll, files). */
export async function hrRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const [company, person] = (await hrSession).split(":");
  try {
    return await api<T>(`/hr/${path}${path.includes("?") ? "&" : "?"}company=${company}&person=${person}`, init);
  } catch (error) {
    // The app reads the session again, and reloads into it (session-provider.tsx).
    if (error instanceof APIError && error.code === "session_moved") window.dispatchEvent(new Event("janus-session-changed"));
    throw error;
  }
}

const bindingOf = (id: string) => BINDINGS.find((binding) => id.startsWith(`${binding.kind}:`) && owns(binding, keyOf(id)))!;
const keyOf = (id: string) => id.slice(id.indexOf(":") + 1);
/** The record whose queue a change waits in. */
const lineOf = (id: string) => `${PARENT_KIND[bindingOf(id).kind] ?? bindingOf(id).kind}:${keyOf(id)}`;
/** The "done" messages of each change on its way. */
const announced = new Map<string, Said>();
const clashed = (said?: Said) => {
  takeBackDone(said);
  toast.error("Someone else changed this just now. Showing the latest.");
};

const keepPending = () => !owner || keepHrEdits(owner, pending.size ? Object.fromEntries(pending) : null);

/** The change is over: the server has it (`saved`), or it was refused. */
function settle(id: string, saved: boolean) {
  pending.delete(id);
  announced.delete(id);
  keepPending();
  const then = onTaken.get(id) ?? [];
  onTaken.delete(id);
  if (saved) then.forEach((run) => run());
}

/** Takes over what other pages of this browser left unsaved. */
function adopt() {
  for (const { text, drop } of otherHrEdits(owner)) {
    const edits = Object.entries((JSON.parse(text) ?? {}) as Record<string, Edit>).filter(([id]) => bindingOf(id));
    // The same record changed in two tabs: this one's goes first, the other waits for the next page.
    if (edits.some(([id]) => pending.has(id))) continue;
    for (const [id, edit] of edits) pending.set(id, edit);
    if (keepPending()) drop();
  }
}

/** Compares a waiting change with the record as the server has it now, and says what is left to do. */
function rebase(id: string, edit: Edit, now: ServerRecord | undefined): "taken" | "send" | "lost" {
  if (now ? edit.data && canonical(now.data) === canonical(edit.data) : !edit.data) return "taken";
  // The server writes who and when on an entry of the HR log, so the one there is this one.
  if (now && bindingOf(id).kind === "audit") return "taken";
  const setting = bindingOf(id).shape === "setting";
  const unchanged = edit.version === null ? (now ? canonical(now.data) === canonical(edit.was) : setting) : edit.version === (now?.version ?? 0);
  if (unchanged) {
    edit.version = now?.version ?? 0;
    return "send";
  }
  // Lists kept as one setting, as the holidays are: what others added or removed stays, with this change on top.
  if (!setting || !now || !edit.was || !Array.isArray(now.data.value) || !Array.isArray(edit.data?.value)) return "lost";
  const merge = mergeCopies("", edit.was, edit.data!, now.data);
  if (merge.clash) clashed(announced.get(id));
  Object.assign(edit, { data: merge.data, was: now.data, version: now.version });
  return merge.changed ? "send" : "taken";
}
const recordIn = (result: Records, id: string) => result.records[bindingOf(id).kind]?.find((record) => record.key === keyOf(id));

function apply(result: Records) {
  admin = result.admin;
  read = true;
  adopt();
  const again: string[] = [];
  for (const [id, edit] of [...pending]) {
    if (queue.has(lineOf(id))) continue; // on its way: its answer decides
    const left = rebase(id, edit, recordIn(result, id));
    if (left === "send") again.push(id);
    if (left === "lost") clashed(announced.get(id));
    if (left !== "send") settle(id, left === "taken");
  }
  known.clear();
  applying = true;
  for (const store of STORE_NAMES.keys()) {
    const patch: Record<string, unknown> = {};
    const state = store.getState() as Record<string, unknown>;
    for (const binding of BINDINGS.filter((item) => item.store === store)) {
      const records = (result.records[binding.kind] ?? []).filter((record) => owns(binding, record.key));
      // A change the server has not taken stays on screen.
      for (const [id, edit] of pending) {
        if (bindingOf(id) !== binding) continue;
        const at = records.findIndex((record) => record.key === keyOf(id));
        if (!edit.data) { if (at >= 0) records.splice(at, 1); }
        else if (at >= 0) records[at] = { ...records[at], data: edit.data };
        else records.unshift({ kind: binding.kind, key: keyOf(id), version: 0, data: edit.data });
      }
      for (const record of records) known.set(`${binding.kind}:${record.key}`, { version: record.version, json: JSON.stringify(record.data) });
      patch[binding.field] = fromRecords(binding, records, state[binding.field]);
    }
    store.setState(patch);
  }
  applying = false;
  // What the server does not have is kept apart (`pending`), so these are only copies.
  markHrSaved(true);
  keepPending();
  for (const id of again) enqueue(id);
}

/** What the person is asked about old records nobody can tell the company of (components/hr-people/older-records.tsx). */
export interface OlderRecords { employees: number; others: number; canAdd: boolean }
export const useOlderRecords = create<{ found: OlderRecords | null }>(() => ({ found: null }));

/** One set of old records, against what this company's server has. */
function compareUnknown(place: string, { records }: Records) {
  const all: Array<{ kind: string; item: Item; there: boolean }> = [];
  const held = (kind: string, id: string) => records[kind]?.find((record) => record.key === id)?.data;
  const text = (value: unknown) => String(value ?? "").trim().toLowerCase();
  // Every company's first employee has the same id, so the id alone does not say it is the same person.
  const samePerson = (a: Item, b: Item) => (Boolean(text(a.email)) && text(a.email) === text(b.email)) || (Boolean(text(a.name)) && text(a.name) === text(b.name));
  for (const store of STORE_NAMES.keys()) {
    const { name, version, migrate } = (store as unknown as { persist: { getOptions: () => { name: string; version?: number; migrate?: (state: unknown, version: number) => unknown } } }).persist.getOptions();
    const copy = JSON.parse(readUnknownHr(place, name) ?? "null") as { state: unknown; version?: number } | null;
    if (!copy) continue;
    const state = (migrate && copy.version !== version ? migrate(copy.state, copy.version ?? 0) : copy.state) as Record<string, unknown>;
    for (const binding of BINDINGS.filter((item) => item.store === store)) {
      if (binding.shape === "setting") {
        // Company policies, holidays and teams are lists inside one setting, which the server already has.
        const list = state[binding.field];
        const here = held(binding.kind, settingKey(binding))?.value;
        const ids = new Set(Array.isArray(here) ? here.map((item: Item) => item?.id) : []);
        if (Array.isArray(list)) for (const item of list as Item[]) if (item?.id) all.push({ kind: binding.kind, item, there: ids.has(item.id) });
      } else {
        if (binding.kind !== READ_ONLY) for (const item of toRecords(binding, state[binding.field])) {
          const data = held(binding.kind, item.id);
          all.push({ kind: binding.kind, item, there: Boolean(data) && (binding.kind !== "employee" || samePerson(item, data!)) });
        }
      }
    }
  }
  const missing = all.filter((record) => !record.there);
  // An id that is someone else here: the rest would be filed under the wrong people.
  const others = missing.some(({ kind, item }) => kind === "employee" && held(kind, item.id));
  const upload: Record<string, Item[]> = {};
  if (!others) for (const { kind, item } of missing) if (kind !== "config" && !records[kind]?.length) (upload[kind] ??= []).push(item);
  // With no employee to tell by, nothing says whose they are, so they are never taken for a copy.
  return { missing, upload, copy: !missing.length && all.some(({ kind }) => kind === "employee") };
}

/** Old records this company's server has are only a copy, and go; the person is asked about the others. */
function settleUnknown(result: Records): OlderRecords | null {
  const sets = unknownHr().map((place) => ({ place, ...compareUnknown(place, result) }));
  for (const set of sets) if (set.copy) dropUnknownHr(set.place);
  const missing = sets.flatMap((set) => set.missing);
  const employees = missing.filter(({ kind }) => kind === "employee").length;
  return missing.length ? { employees, others: missing.length - employees, canAdd: sets.some((set) => Object.keys(set.upload).length > 0) } : null;
}

/** "Add them": uploads the old records of kinds this company's server lacks. Returns what is still only in this browser. */
export async function addOlderRecords(): Promise<OlderRecords | null> {
  let result = await readRecords();
  for (const place of unknownHr()) {
    const { upload } = compareUnknown(place, result);
    if (Object.keys(upload).length) result = await hrApi<Records>("/seed", { method: "POST", body: JSON.stringify({ records: upload }) });
  }
  apply(result);
  return settleUnknown(result);
}

let pulling: Promise<void> | null = null;

/** Loads the server's records (exported for its test). Calls made while one is running share it, so the upload runs once. */
export function pull(): Promise<void> {
  pulling ??= load()
    .catch((error) => {
      // Also for what a page before this one left, which is taken over once the records are read.
      if (unreachable(error) && (pending.size || (owner && otherHrEdits(owner).length))) retryLater();
      throw error;
    })
    .finally(() => { pulling = null; opened = true; });
  return pulling;
}

/** The server's records, read again when a change was taken meanwhile: it may not be in them. */
async function readRecords(): Promise<Records> {
  for (;;) {
    const before = taken;
    const result = await hrApi<Records>("");
    if (before === taken) return result;
  }
}

async function load() {
  let result = await readRecords();
  const some = () => BINDINGS.some((binding) => binding.shape !== "setting" && toRecords(binding, (binding.store.getState() as Record<string, unknown>)[binding.field]).length > 0);
  if (!result.admin && !read && !hrSaved() && some()) setHrAside();
  if (result.admin) {
    if (takeHrBack()) {
      applying = true;
      for (const store of STORE_NAMES.keys()) void (store as unknown as { persist: { rehydrate: () => void } }).persist.rehydrate();
      applying = false;
    }
    // Kinds the server has none of yet, but this HR admin's browser does: upload them once.
    const upload: Record<string, unknown[]> = {};
    for (const binding of BINDINGS) {
      if (binding.kind === READ_ONLY || (result.records[binding.kind] ?? []).some((record) => owns(binding, record.key))) continue;
      const local = toRecords(binding, (binding.store.getState() as Record<string, unknown>)[binding.field]).filter((record) => !refused.has(`${binding.kind}:${record.id}`));
      if (local.length) upload[binding.kind] = [...(upload[binding.kind] ?? []), ...local];
    }
    if (Object.keys(upload).length) {
      result = await hrApi<Records>("/seed", { method: "POST", body: JSON.stringify({ records: upload }) });
      toast.success("HR records moved to the server. Everyone now sees the same, by their access.");
    }
  }
  const first = !read;
  apply(result);
  if (first && result.admin) useOlderRecords.setState({ found: settleUnknown(result) });
}

function retryLater() {
  retry ??= setTimeout(() => {
    retry = undefined;
    void pull().catch(() => undefined);
  }, RETRY_MS);
}

/** Saves one record's change, after any earlier save of the same record, so versions stay in order. */
function enqueue(id: string) {
  const line = lineOf(id);
  const before = queue.get(line) ?? Promise.resolve(true);
  // An earlier save sends the latest change, so there may be nothing left.
  const next = before.then((last) => (pending.has(id) ? save(id) : last));
  queue.set(line, next);
  inFlight += 1;
  trackHrSave(next);
  void next.then(() => {
    inFlight -= 1;
    if (queue.get(line) === next) queue.delete(line);
  });
}

/** Calls `then` once the server has taken the record's latest change, also when that is only later. After
 * a refused one, the person has been told and the screen shows the server's copy again, so nothing
 * says or logs that it was done. */
export async function whenSaved(kind: string, id: string, then: () => void) {
  const record = `${kind}:${id}`;
  if (await (queue.get(record) ?? !pending.has(record))) then();
  else if (pending.has(record)) onTaken.set(record, [...(onTaken.get(record) ?? []), then]);
}

/** What the server refused: it is still on screen until the records are read again, but never uploaded. */
const refused = new Set<string>();

/** A save did not go through. One the server never judged is kept, any other is over. */
function failed(id: string, error: unknown): false {
  const moved = error instanceof APIError && (error.status === 401 || error.code === "session_moved");
  if (moved) explain(error);
  else if (unreachable(error)) {
    tellWaiting(keepPending());
    retryLater();
  } else {
    takeBackDone(announced.get(id));
    settle(id, false);
    refused.add(id);
    // One action can change several records: it is told once.
    const text = `Your change was not saved. ${errorText(error)}`;
    toast.error(text, { id: text });
    void pull().catch(() => undefined);
  }
  return false;
}

const MAX_TRIES = 5;
/** Sends a record's change. True once the server has it; a change made meanwhile is the next one's. */
async function save(id: string): Promise<boolean> {
  const binding = bindingOf(id);
  const path = `/${binding.kind}/${encodeURIComponent(keyOf(id))}`;
  // Nothing is sent before the server's copy is known, nor an entry before the record it hangs off.
  if (!read || (lineOf(id) !== id && pending.has(lineOf(id)))) return failed(id, new APIError("", 0, "network"));
  for (let tries = 1; ; tries += 1) {
    const edit = pending.get(id)!;
    const { data } = edit;
    try {
      if (!data) await hrApi(path, { method: "DELETE" });
      const saved = data && await hrApi<ServerRecord>(path, { method: "PUT", body: JSON.stringify({ data, expected_version: edit.version ?? 0 }) });
      taken += 1;
      const later = pending.get(id);
      if (later && later !== edit) {
        // Changed again meanwhile: that is a change to what was just saved.
        Object.assign(later, { version: saved?.version ?? 0, was: later.was && saved?.data });
        if (saved && known.has(id)) known.set(id, { version: saved.version, json: known.get(id)!.json });
        keepPending();
        return true;
      }
      if (saved) {
        known.set(id, { version: saved.version, json: JSON.stringify(saved.data) });
        // The server may keep parts of a record this person may not change; show what it kept.
        if (binding.shape !== "setting" && JSON.stringify(saved.data) !== JSON.stringify(data)) show(binding, saved.data);
      }
      settle(id, true);
      // The list now has what others added to it, which this screen does not show yet.
      if (tries > 1) void pull().catch(() => undefined);
      return true;
    } catch (error) {
      if (!data && error instanceof APIError && error.status === 404) {
        settle(id, true);
        return true;
      }
      if (!(error instanceof APIError && error.code === "version_conflict") || tries === MAX_TRIES) return failed(id, error);
    }
    let left: ReturnType<typeof rebase>;
    try {
      left = rebase(id, pending.get(id)!, recordIn(await hrApi<Records>(""), id));
    } catch (error) {
      return failed(id, error);
    }
    if (left === "send") continue;
    const said = announced.get(id);
    settle(id, left === "taken");
    if (left === "lost") clashed(said);
    void pull().catch(() => undefined);
    return left === "taken";
  }
}

/** Puts a record on screen as the server keeps it. */
function show(binding: Binding, data: Item) {
  applying = true;
  binding.store.setState((state: object) => {
    const current = (state as Record<string, unknown>)[binding.field];
    return binding.shape === "list"
      ? { [binding.field]: ((current as Item[]) ?? []).map((item) => (item.id === data.id ? data : item)) }
      : { [binding.field]: { ...((current as Record<string, unknown>) ?? {}), [data.id]: data.value } };
  });
  applying = false;
}

/** Keeps a change and sends it. A second one to a record still waiting takes the first one's place. */
function change(id: string, data: Item | null) {
  const had = known.get(id);
  const before = pending.get(id);
  const { version, was } = before ?? { version: had ? had.version : 0, was: had && (had.version === null || Array.isArray((data as Item | null)?.value)) ? (JSON.parse(had.json) as Item) : undefined };
  refused.delete(id);
  if (!announced.has(id)) announced.set(id, new Set());
  noteDone(announced.get(id)!);
  pending.set(id, { data, version, was });
  keepPending();
  if (data) known.set(id, { version: had ? had.version : 0, json: JSON.stringify(data) });
  else known.delete(id);
  enqueue(id);
}

function push(binding: Binding, value: unknown, before: unknown) {
  if (binding.kind === READ_ONLY) return;
  // Until the server has been read, the browser's copy tells what is changed; who may change it, the server decides.
  if (!read) {
    if (!opened) return;
    for (const record of toRecords(binding, before)) if (!known.has(`${binding.kind}:${record.id}`)) known.set(`${binding.kind}:${record.id}`, { version: null, json: JSON.stringify(record) });
  }
  // Someone who is not HR only sends what they may change; the rest stays as the server has it.
  if (read && !admin && !SELF_SERVICE.has(binding.kind)) return;
  const seen = new Set<string>();
  for (const record of toRecords(binding, value)) {
    const id = `${binding.kind}:${record.id}`;
    seen.add(id);
    if (known.get(id)?.json !== JSON.stringify(record)) change(id, record);
  }
  if (binding.shape === "setting") return;
  // A record removed on screen is deleted on the server; only HR may, and the server checks.
  for (const id of [...known.keys()]) {
    if (!id.startsWith(`${binding.kind}:`) || seen.has(id)) continue;
    if (read && !admin && !WITHDRAWABLE.has(binding.kind)) known.delete(id);
    else change(id, null);
  }
}

/** Sends each change the screens make, until the returned function is called (exported for its test). */
export function watchHr(): () => void {
  const unsubscribers = [...STORE_NAMES.keys()].map((store) =>
    store.subscribe((state, previous) => {
      if (applying) return;
      for (const binding of BINDINGS.filter((item) => item.store === store)) {
        const [next, before] = [state, previous].map((copy) => (copy as Record<string, unknown>)[binding.field]);
        if (next !== before) push(binding, next, before);
      }
    }),
  );
  return () => unsubscribers.forEach((unsubscribe) => unsubscribe());
}

/** Keeps the HR stores and the server in step while an HR screen is open. Does nothing in the preview. */
export function useHrServerSync() {
  const [ready, setReady] = React.useState(false);
  React.useEffect(() => {
    let stopped = false;
    void pull()
      .catch((error) => toast.error(`HR records could not be loaded: ${errorText(error)}`))
      .finally(() => { if (!stopped) setReady(true); });
    const unwatch = watchHr();
    // Other people's changes arrive on focus and every minute, when nothing of ours is saving.
    const refresh = () => { if (!inFlight) void pull().catch(() => undefined); };
    const timer = setInterval(refresh, REFRESH_MS);
    window.addEventListener("focus", refresh);
    return () => {
      stopped = true;
      unwatch();
      clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, []);
  return ready;
}
