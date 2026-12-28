"use client";

import { toast } from "sonner";
import type { StateStorage } from "zustand/middleware";
import { api, APIError } from "@/lib/api/client";
import { canonical, changesOnly, mergeCopies, onlyMirrored, withNumbers, type Merged, type Renumbering, type StoreCopy } from "@/lib/stores/merge-copies";

/**
 * Saves the operational stores on the server, one document per store and company (the backend's
 * workspace_state table). The browser keeps a copy in localStorage so a screen still works when the
 * server cannot be reached.
 *
 * Every save names the version it was based on. If someone else saved first, now or while this
 * browser was offline, only what changed here is put on top of their copy (merge-copies.ts); a record
 * both changed stays as they saved it, and the user is told.
 *
 * localStorage is shared by every tab of the browser, so each page keeps its own unsaved edits, under
 * its own id. Whichever tab saves or loads next sends them all: also those of a tab closed offline.
 *
 * It is also shared by everyone who uses the browser. The copies belong to one person in one company
 * (`OWNER_KEY`); unsaved edits carry theirs in their key, and are only shown and sent as that person's,
 * in that company. Every request says who it is for, so the server refuses it once another tab has moved
 * the session. When the session ends, the copies go (lib/auth/leave-browser.ts).
 */

/** The stores that sync. Each name must match the backend's STORE_PERMISSIONS keys. */
export const SYNCED_STORES = new Set([
  "janus.finance.v1",
  "janus.vendors.v1",
  "janus.period-lock.v1",
  "janus.workflow-rules.v1",
  "janus.operations.v1",
  "janus.projects.v1",
  "janus.it.v1",
  "janus.renewals.v1",
  "janus.feedback.v1",
  "janus.record-documents.v1",
  "janus.crm-records.v1",
]);

const DEBOUNCE_MS = 400;
/** How long a store waits for the server before it opens with the browser's copy; a later answer is shown when it comes. */
const OPEN_MS = 4000;
/** How often to ask again for a store the server did not answer about. */
const RETRY_MS = 15_000;
/** What the server holds, as this browser last saw or saved it, per store. */
const server = new Map<string, ServerCopy>();
interface ServerCopy { version: number; data: StoreCopy }
/**
 * The copy this screen's changes are made on: what it started with (`followStore`), then what it loaded,
 * then what it last saved. A save compares with it to tell a change made here from a record that is only
 * old, or not loaded yet. Kept with unsaved edits, so another page can tell too.
 */
const base = new Map<string, StoreCopy>();
/** What waits to be sent. Without a timer it waits for its store to open. */
const queued = new Map<string, { value: string; said: Said; timer?: ReturnType<typeof setTimeout> }>();
/** Serialise sends per store: the next send waits for the current one to finish. */
const inflight = new Map<string, Promise<unknown>>();
/**
 * Stores that have opened. A change made before that is kept as one to the store's starting state, and
 * put on top of the real records once they are here, so none of them reads as removed.
 */
const loaded = new Set<string>();
/** Stores the server has not answered about in time. */
const late = new Set<string>();
/** The answer that came after all, for the store to open with again. */
const answers = new Map<string, Promise<ServerCopy>>();
/**
 * Screens often set a store to what it already holds as they open; that is not a change, and sending
 * it would make two people viewing the same page refuse each other's saves.
 */
const unchanged = (name: string, value: string) => {
  try {
    return base.has(name) && canonical(base.get(name)) === canonical(JSON.parse(value));
  } catch {
    return false;
  }
};
/** This page load, for its unsaved edits' keys: in time order, as a later page starts from what earlier ones left. */
export const PAGE = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
/** Whose copies of the stores this browser holds: "<company>:<person>". */
export const OWNER_KEY = "janus.store-owner";
/** The company the session is in; other tabs watch it (lib/company/live-company.ts). */
export const TENANT_KEY = "janus.live-tenant";
/** Who this page is for, as "<company>:<person>". */
let owner = "";
/** Set once this page's session is over, or someone else's: nothing more is written to the browser. */
let closed = false;
/** The person whose unsaved edits a key holds; null for any other key. */
export const editsPerson = (key: string) => /:edits:[^:]*:([^:]*):/.exec(key)?.[1] ?? null;
const editsOf = (name: string, who = owner) => `${name}:edits:${who}:`;
const ownKey = (name: string) => editsOf(name) + PAGE;

const synced = (name: string) => SYNCED_STORES.has(name);

/**
 * Who may read and change each store, as the server decides (backend state/router.py:
 * READ_PERMISSIONS and STORE_PERMISSIONS). A store this person may not read is not asked for, and one
 * they may not change is never sent, so neither ends in a refused request.
 */
const READ: Record<string, string[]> = {
  "janus.finance.v1": ["billing:manage", "projects:manage", "stock:adjust", "leads:read_team"],
  "janus.period-lock.v1": ["billing:manage", "projects:manage", "stock:adjust"],
  "janus.vendors.v1": ["billing:manage", "stock:adjust"],
  "janus.operations.v1": ["stock:adjust", "billing:manage"],
  "janus.projects.v1": ["projects:manage", "billing:manage"],
  "janus.renewals.v1": ["leads:read_team"],
  "janus.feedback.v1": ["leads:read_team"],
  "janus.workflow-rules.v1": ["settings:manage", "billing:manage", "stock:adjust"],
  "janus.it.v1": ["it:manage"],
  "janus.record-documents.v1": [],
  "janus.crm-records.v1": ["leads:read_team"],
};
const WRITE: Record<string, string | string[]> = {
  "janus.finance.v1": "billing:manage",
  "janus.period-lock.v1": "billing:manage",
  "janus.vendors.v1": "stock:adjust",
  "janus.operations.v1": "stock:adjust",
  "janus.projects.v1": "projects:manage",
  "janus.renewals.v1": "leads:read_team",
  "janus.feedback.v1": "leads:read_team",
  "janus.workflow-rules.v1": "settings:manage",
  "janus.it.v1": "it:manage",
  // Any of these saves it; each only the documents of its own records (DOCUMENT_PERMISSIONS).
  "janus.record-documents.v1": ["billing:manage", "stock:adjust"],
  "janus.crm-records.v1": "leads:read_team",
};
let granted: string[] | null = null;
/** The permissions are this tab's last known ones: Janus could not be asked. */
let assumed = false;
/** The permissions of the session this page was painted with, before Janus has confirmed it. */
let painted: string[] | null = null;
let announce: (permissions: string[]) => void = () => {};
const permissionsKnown = new Promise<string[]>((resolve) => { announce = resolve; });

/** The page is painted as this tab's last known person: what they change before the session is confirmed is theirs. */
export function paintStoresFor(permissions: string[], who: string) {
  if (granted) return;
  owner = who;
  painted = permissions;
}

/**
 * Called once the session is known, so stores load only what this person may see, and again whenever it
 * is read again. While Janus cannot be reached (`offline`) it is this tab's last known session: what is
 * added is then kept, and sent once the session is confirmed. Returns true when the page must reload,
 * as it shows what is not this person's to see.
 */
export function setStorePermissions(permissions: string[], who = "", offline = false): boolean {
  if (granted && offline) return false;
  // Before that, only a page with changes made as the person it was painted for is in the way.
  const other = who !== owner && (granted !== null || (painted !== null && queued.size > 0));
  if (other || (granted && [...loaded].some((name) => mayRead(granted!, name) && !mayRead(permissions, name)))) {
    closed = true;
    return true;
  }
  owner = who;
  granted = permissions;
  assumed = offline;
  announce(permissions);
  if (!offline) {
    for (const name of SYNCED_STORES) if (!mayWrite(permissions, name)) refuseUnsaved(name);
    void sendUnsaved();
  }
  return false;
}
/** Whether the copies in this browser are this person's, of this company. */
const ours = () => (local()?.getItem(OWNER_KEY) ?? "") === owner;
const holds = (permissions: string[], needed: string) => permissions.includes("*") || permissions.includes(needed);
const mayRead = (permissions: string[], name: string) => (READ[name] ?? []).length === 0 || (READ[name] ?? []).some((needed) => holds(permissions, needed));
const mayWrite = (permissions: string[] | null, name: string) => permissions !== null && [WRITE[name] ?? "*"].flat().some((needed) => holds(permissions, needed));

function local(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function put(key: string, value: string) {
  if (closed) return;
  try {
    local()?.setItem(key, value);
  } catch {
    // Private mode or no room for it: an older copy would tell changes wrongly, so none is kept.
    local()?.removeItem(key);
  }
}

/** Keeps the server's copy, unless the browser is by now someone else's or another company's. */
function putCopy(name: string, copy: StoreCopy | undefined) {
  if (ours()) put(name, JSON.stringify(copy));
}

const parsed = (text: string | null): StoreCopy => {
  try {
    return JSON.parse(text ?? "null") as StoreCopy;
  } catch {
    return null;
  }
};

/** One page's unsaved edits: the store's value with them, and the copy they were made on. */
interface Unsaved { page: string; keys: string[]; text: string; value: StoreCopy; base: StoreCopy }

const keysOf = (prefix: string) => {
  const store = local();
  return store ? Array.from({ length: store.length }, (_, index) => store.key(index) ?? "").filter((key) => key.startsWith(prefix)).sort() : [];
};

/** The unsaved edits every page of this browser left for this person and company, oldest page first. */
function unsaved(name: string): Unsaved[] {
  const store = local();
  if (!store) return [];
  const text = (key: string) => store.getItem(key) ?? "";
  // Until 27 December 2026 edits were kept whole and with no name: one per page, before that a flag for the browser.
  const flag = `${name}:unsaved`;
  const old = !ours() ? [] : [
    ...(text(flag) === "1" ? [{ page: "", keys: [flag, `${name}:base`], text: "1", value: parsed(text(name)), base: parsed(text(`${name}:base`)) }] : []),
    ...keysOf(`${flag}:`).map((key) => ({ page: key.slice(flag.length + 1), keys: [key, key.replace(":unsaved:", ":base:")], text: text(key), value: parsed(text(key)), base: parsed(text(key.replace(":unsaved:", ":base:"))) })),
  ];
  const now = keysOf(editsOf(name)).map((key) => {
    const edits = parsed(text(key)) as { base: StoreCopy; mine: StoreCopy } | null;
    return { page: key.slice(editsOf(name).length), keys: [key], text: text(key), value: edits?.mine ?? null, base: edits?.base ?? null };
  });
  return [...old, ...now].filter((edits) => edits.value).sort((a, b) => (a.page < b.page ? -1 : 1));
}

const drop = (edits: Pick<Unsaved, "keys">) => edits.keys.forEach((key) => local()?.removeItem(key));

/** A message about a record that is not as the person left it stays until they close it. */
const STAYS = { duration: Infinity, closeButton: true };

/** What this page has in localStorage as unsaved, per store: the store's value, and the text kept of it. */
const keeping = new Map<string, { value: string; text: string }>();

function keep(name: string, value: string) {
  const mine = parsed(value);
  if (!mine) return;
  const text = JSON.stringify({ base: base.get(name) ?? null, mine });
  put(ownKey(name), text);
  const held = local()?.getItem(ownKey(name)) === text;
  if (held) keeping.set(name, { value, text });
  else letGo(name);
  tellKept(name, held);
}

/** Says that a change waits in this browser, while Janus does not answer. */
function tellKept(name: string, held: boolean) {
  if (!assumed && !late.has(name)) return;
  // Figures the screen read from their own API are nothing the person changed.
  if (onlyMirrored(name, base.get(name) ?? null, parsed(queued.get(name)?.value ?? keeping.get(name)?.value ?? null))) return;
  tellWaiting(held);
}

/** Says that a change could not be sent, and whether this browser keeps it. */
export function tellWaiting(held: boolean) {
  if (held) toast.warning("Janus can't be reached. Your changes are kept in this browser and saved when it is back.", { id: "store-offline" });
  else toast.error("Janus can't be reached and this browser has no room to keep your change, so it is not saved.", { ...STAYS, id: "store-offline" });
}

function letGo(name: string) {
  keeping.delete(name);
  local()?.removeItem(ownKey(name));
}

/** Another tab sent this page's edits (they are gone from localStorage): the next change is made on top of them. */
function noticeSent(name: string) {
  const kept = keeping.get(name);
  if (closed || !kept || !local() || local()?.getItem(ownKey(name)) !== null) return;
  base.set(name, parsed(kept.value));
  keeping.delete(name);
}

/** How each store's screen takes new numbers, and opens again when the server's copy comes late. */
const screens = new Map<string, { renumber: (changes: Renumbering[]) => void; reopen: () => void }>();

interface PersistedStore<S> {
  getState: () => S;
  setState: (change: (state: S) => S) => void;
  persist: { getOptions: () => { name?: string; version?: number; partialize?: (state: S) => unknown }; rehydrate: () => unknown };
}
/** Every synced store is followed as soon as it is made: what it starts with tells the changes made before it has opened. */
export function followStore<S extends object>(store: PersistedStore<S>) {
  const { name = "", version, partialize = (state: S) => state } = store.persist.getOptions();
  if (typeof window === "undefined" || !synced(name)) return;
  base.set(name, parsed(JSON.stringify({ state: partialize(store.getState()), version })));
  screens.set(name, {
    renumber: (changes) => store.setState((state) => withNumbers(state, changes)),
    reopen: () => void store.persist.rehydrate(),
  });
}

/** Resolves once a store has opened, for rows of another API that are matched with the ones it holds. */
export const storeOpened = (store: { persist: { hasHydrated: () => boolean; onFinishHydration: (then: () => void) => () => void } }) => new Promise<void>((resolve) => {
  if (store.persist.hasHydrated()) return resolve();
  const stop = store.persist.onFinishHydration(() => { stop(); resolve(); });
});

/** How many saves of a store wait for an earlier one, and the stores whose screen shows what was not taken. */
const waiting = new Map<string, number>();
const behind = new Set<string>();

const MAX_TRIES = 5;
/** A store's address, saying which company and person this page is for. A server from before this ignores it. */
function address(name: string) {
  const [company, person] = owner.split(":");
  return `/workspace-state/${name}${person ? `?company=${company}&person=${person}` : ""}`;
}

/** The server's copy of a store. Calls made while one is running share it. */
const reading = new Map<string, Promise<ServerCopy>>();
function read(name: string): Promise<ServerCopy> {
  const running = reading.get(name);
  if (running) return running;
  const next = api<ServerCopy>(address(name)).then((copy) => {
    late.delete(name);
    return copy;
  }).finally(() => reading.delete(name));
  reading.set(name, next);
  return next;
}

/** Whether Janus gave no answer of its own: asking again later can help. */
export const unreachable = (error: unknown) => !(error instanceof APIError) || [0, 408, 429].includes(error.status) || error.status >= 500;

/** The "done" messages a change was announced with. */
export type Said = Set<string | number>;
const doneShown = () => toast.getToasts().filter((shown) => "type" in shown && shown.type === "success").map((shown) => shown.id);

/** Adds to `said` the "done" that the screen making a change shows for it, right after making it. */
export function noteDone(said: Said) {
  const before = new Set(doneShown());
  setTimeout(() => { for (const id of doneShown()) if (!before.has(id)) said.add(id); }, 0);
}

/** Takes back the "done" of a change that turned out not to be saved. Those of other changes stay. */
export const takeBackDone = (said?: Said) => said?.forEach((id) => toast.dismiss(id));

/** Whether something this person made was not taken. */
const notTaken = (merges: Merged[]) => merges.some((merge) => merge.clash || merge.refused.length > 0);

/** Tells the person where the merged copy is not what they made. */
function tellMerged(merges: Merged[], then: string, said?: Said) {
  if (notTaken(merges)) takeBackDone(said);
  if (merges.some((merge) => merge.clash)) toast.error(`Someone else changed this just now. ${then}`);
  for (const why of merges.flatMap((merge) => merge.refused)) toast.error(`${why} ${then}`, STAYS);
  for (const { from, to } of merges.flatMap((merge) => merge.renumberings)) toast.warning(`${from} was already taken. Yours is now ${to}.`, STAYS);
}

/** Why a save was not taken, when the person can do something about it. The edits are kept. */
export function explain(error: unknown) {
  if (!(error instanceof APIError)) return;
  const stays = { ...STAYS, id: "store-session", action: { label: "Reload", onClick: () => window.location.reload() } };
  if (error.status === 401) toast.error("You have been signed out, so your change is not saved yet. It is kept in this browser until you sign in again.", stays);
  if (error.code === "session_moved") toast.error("This browser is now open in another company or account, so your change was not saved there. It is kept, and saved when you open this company again.", stays);
}

/**
 * Sends this browser's changes, on top of what the server holds: this screen's (`value`), and what
 * other pages left unsaved. When someone else saved first it reads their copy and tries again. `then`
 * says what the user sees after a clash. True once the server has it all.
 */
async function send(name: string, value: string | null, then?: string, said?: Said): Promise<boolean> {
  noticeSent(name);
  const mine = value === null ? null : parsed(value);
  const was = base.get(name);
  const others = unsaved(name).filter((edits) => edits.page !== PAGE);
  const all = [...others, ...(mine ? [{ page: PAGE, value: mine, base: base.get(name) ?? null }] : [])].sort((a, b) => (a.page < b.page ? -1 : 1));
  try {
    for (let tries = 0; tries < MAX_TRIES; tries += 1) {
      const held = server.get(name) ?? await read(name);
      server.set(name, held);
      let data = held.data;
      const merges = all.map((edits) => {
        const merge = mergeCopies(name, edits.base, edits.value!, data);
        data = merge.data;
        return { ...merge, own: edits.value === mine };
      });
      if (merges.some((merge) => merge.changed)) {
        try {
          server.set(name, await api<ServerCopy>(address(name), {
            method: "PUT",
            body: JSON.stringify({ data, expected_version: held.version }),
          }));
        } catch (error) {
          if (!(error instanceof APIError && error.code === "version_conflict")) throw error;
          server.delete(name);
          continue;
        }
      }
      // What was not taken goes off the screen too, once what was changed there meanwhile is saved.
      if (!then && notTaken(merges) && screens.has(name)) behind.add(name);
      tellMerged(merges, then ?? (behind.has(name) ? "Showing the latest." : "Reload to see the latest."), said);
      // The server's copy has others' changes too, and keeps a customer's erased details out.
      putCopy(name, server.get(name)?.data);
      late.delete(name);
      // A tab still open may have added to its edits meanwhile: those stay, for the next save.
      for (const edits of others) if (local()?.getItem(edits.keys[0]) === edits.text) drop(edits);
      if (!mine) return true;
      const numbers = merges.filter((merge) => merge.own).flatMap((merge) => merge.renumberings);
      // Unless the store has opened with the server's copy since: the next changes are made on that.
      if (base.get(name) === was) base.set(name, withNumbers(mine, numbers));
      const next = queued.get(name)?.value;
      letGo(name);
      if (next !== undefined) keep(name, next);
      if (numbers.length) screens.get(name)?.renumber(numbers);
      if (behind.has(name) && !queued.has(name) && !waiting.get(name)) {
        behind.delete(name);
        answers.set(name, Promise.resolve(server.get(name)!));
        screens.get(name)?.reopen();
      }
      return true;
    }
  } catch (error) {
    /* The server could not be reached or refused: the edits are kept, for the next save or load. */
    explain(error);
  }
  return false;
}

function flush(name: string) {
  const entry = queued.get(name);
  queued.delete(name);
  if (entry) void enqueue(name, () => entry.value, undefined, entry.said);
}

function enqueue(name: string, value: () => string | null, then?: string, said?: Said): Promise<boolean> {
  // Wait for any in-flight send to finish before starting the next one.
  const previous = inflight.get(name) ?? Promise.resolve();
  waiting.set(name, (waiting.get(name) ?? 0) + 1);
  const next = previous.then(() => {
    waiting.set(name, waiting.get(name)! - 1);
    return closed || assumed ? false : send(name, value(), then, said);
  });
  inflight.set(name, next);
  return next.finally(() => { if (inflight.get(name) === next) inflight.delete(name); });
}

/** Sends what is waiting in the stores this page has open, or (`all`) in every store. */
export async function sendUnsaved(all = false) {
  await Promise.all([...(all ? SYNCED_STORES : loaded)].map(async (name) => {
    const entry = queued.get(name);
    if (entry) clearTimeout(entry.timer);
    queued.delete(name);
    if (!mayWrite(granted, name) || !(entry || inflight.has(name) || unsaved(name).length)) return;
    await enqueue(name, () => entry?.value ?? keeping.get(name)?.value ?? null, undefined, entry?.said);
  }));
}

/** Drops the unsaved edits to a store this person may not change any more, and says so: they can never be sent. */
function refuseUnsaved(name: string) {
  clearTimeout(queued.get(name)?.timer);
  queued.delete(name);
  const left = unsaved(name);
  if (!left.length) return;
  left.forEach(drop);
  toast.error("Some changes kept in this browser were not saved: you may no longer change those records.", { ...STAYS, id: "store-refused" });
}

/** Drops this browser's copy of a store and every unsaved edit to it. */
function forget(name: string) {
  refuseUnsaved(name);
  if (ours()) local()?.removeItem(name);
  letGo(name);
}

/** What this screen has changed and the server has not taken. */
const ownEdits = (name: string) => queued.get(name)?.value ?? keeping.get(name)?.value ?? null;

/** What a store opens with: a copy of the server's, with every page's unsaved edits, which stay waiting. */
function shown(name: string, copy: StoreCopy): string | null {
  const theirs = unsaved(name).filter((edits) => edits.page !== PAGE).reduce((data, edits) => mergeCopies(name, edits.base, edits.value!, data).data as StoreCopy, copy);
  const mine = parsed(ownEdits(name));
  const was = base.get(name) ?? null;
  // With no copy at all the screen goes on as it started, with what was added to it.
  if (theirs) base.set(name, theirs);
  if (!mine) return theirs && JSON.stringify(theirs);
  const merge = theirs ? mergeCopies(name, was, mine, theirs) : null;
  if (merge) tellMerged([merge], "Showing the latest.", queued.get(name)?.said);
  if (merge && !merge.changed) {
    clearTimeout(queued.get(name)?.timer);
    queued.delete(name);
    letGo(name);
    return JSON.stringify(theirs);
  }
  const value = JSON.stringify(merge?.data ?? mine);
  waitToSend(name, value);
  return value;
}

/** Shows the server's copy when it comes after all, and sends what waited for it; asks again while there is no answer. */
function openLater(name: string, asked: Promise<ServerCopy>) {
  const open = () => {
    if (closed) return;
    answers.set(name, asked);
    screens.get(name)?.reopen();
  };
  asked.then(open, (error) => {
    if (!unreachable(error)) open();
    else if (!closed) setTimeout(() => { if (!closed) openLater(name, read(name)); }, RETRY_MS);
  });
}

/** The answer, or "can't be reached" when it takes too long. */
function inTime<T>(answer: Promise<T>, limit: number): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const slow = new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new APIError("", 0, "network")), limit); });
  return Promise.race([answer, slow]).finally(() => clearTimeout(timer));
}

/** The store's stored value: the server's copy, with this browser's unsaved edits, which are sent first. */
async function load(name: string): Promise<string | null> {
  const permissions = await permissionsKnown;
  const cached = ours() ? parsed(local()?.getItem(name) ?? null) : null;
  // Not this person's workspace: forget any copy this browser kept from before, and show nothing.
  if (!mayRead(permissions, name)) {
    forget(name);
    return null;
  }
  let doc: ServerCopy;
  const asked = answers.get(name) ?? read(name);
  answers.delete(name);
  try {
    // The session has had its time already when it is only assumed.
    doc = await inTime(asked, assumed ? 0 : OPEN_MS);
  } catch (error) {
    if (error instanceof APIError && error.status === 403) {
      forget(name);
      return null;
    }
    // Another tab moved the session: the app reads it again, and reloads into it (session-provider.tsx).
    if (error instanceof APIError && error.code === "session_moved") window.dispatchEvent(new Event("janus-session-changed"));
    if (unreachable(error)) {
      late.add(name);
      openLater(name, asked);
    }
    return shown(name, cached);
  }
  // A save may have been taken since this was asked.
  if ((server.get(name)?.version ?? -1) < doc.version) server.set(name, doc);
  // Edits to a store this person may not change (any more) would be refused.
  if (!mayWrite(granted, name)) {
    if (doc.data) putCopy(name, doc.data);
    return shown(name, doc.data);
  }
  // What only this browser has: edits from before or since the page opened, or a whole store the server never got.
  const left = unsaved(name).length > 0 || queued.has(name);
  if (left || (cached && !doc.data)) {
    const sending = enqueue(name, () => {
      const mine = ownEdits(name);
      clearTimeout(queued.get(name)?.timer);
      // Without room in the browser this is the only copy, so it goes once it is sent.
      if (keeping.has(name)) queued.delete(name);
      return mine ?? (left ? null : JSON.stringify(cached));
    }, "Showing the latest.", queued.get(name)?.said);
    // A save that hangs does not keep the store shut: it opens with what is being saved.
    await inTime(sending, OPEN_MS).catch(() => late.add(name));
    const latest = server.get(name)?.data ?? null;
    if (!latest && !left) return JSON.stringify(cached);
    return shown(name, latest);
  }
  const latest = server.get(name)?.data ?? null;
  if (latest) putCopy(name, latest);
  return shown(name, latest);
}

/** True while any synced store holds edits the server has not taken yet. */
export function hasUnsavedStores() {
  return [...SYNCED_STORES].some((name) => queued.has(name) || inflight.has(name) || ((granted === null || mayWrite(granted, name)) && unsaved(name).length > 0));
}

/** Notes kept only in the browser until 2026, moved to the account when My notes is next opened. */
const oldNotes = (key: string) => key.startsWith("janus.personal-tasks.v1") && Boolean((parsed(local()?.getItem(key) ?? null)?.state as { tasks?: unknown[] } | undefined)?.tasks?.length);

/** A key of localStorage that holds work Janus has not taken yet, or what is needed to send it. */
export const isUnsavedKey = (key: string) => /^janus\..*:(edits|unsaved|base)(:|$)/.test(key) || local()?.getItem(`${key}:unsaved`) === "1" || oldNotes(key);

/** True while this browser holds any such work: another tab's, or this person's in another company, too. */
export const browserHasUnsaved = () => keysOf("janus.").some((key) => (/:(edits:.*|unsaved(:.*)?)$/.test(key) && parsed(local()?.getItem(key) ?? null) !== null) || oldNotes(key));

/** Stops this page writing to the browser: its session is over. */
export function closeStores() {
  closed = true;
}

/** Cuts the unsaved edits down to the changes themselves, for the time nobody is signed in. */
export function trimUnsaved() {
  for (const key of keysOf("janus.").filter(editsPerson)) {
    const edits = parsed(local()?.getItem(key) ?? null) as { base: StoreCopy; mine: Record<string, unknown> } | null;
    if (edits?.mine) local()?.setItem(key, JSON.stringify(changesOnly(edits.base, edits.mine)));
  }
}

/**
 * Takes the browser over for this person and company once the server has confirmed who they are. Someone
 * else's copies and unsaved edits go: they would be shown, or sent, as this person's. This person's own
 * edits in another company stay, for when they open it.
 */
export function claimStores(who: string, sameCompany: boolean) {
  const store = local();
  if (!store) return;
  const before = store.getItem(OWNER_KEY);
  const person = who.split(":")[1];
  // With no owner recorded, copies of the same company are from before owners were, and stay.
  const keepCopies = before === who || (before === null && sameCompany);
  for (const name of SYNCED_STORES) {
    for (const key of keysOf(name)) if (editsPerson(key) ? editsPerson(key) !== person : !keepCopies) store.removeItem(key);
  }
  store.setItem(OWNER_KEY, who);
}

export const workspaceStorage: StateStorage = {
  getItem: (name) => {
    // On the server there is no browser copy and no session, so the store starts empty and loads in the browser.
    if (typeof window === "undefined") return null;
    if (!synced(name)) return local()?.getItem(name) ?? null;
    return load(name).finally(() => {
      loaded.add(name);
      const waiting = queued.get(name);
      if (waiting) waiting.timer ??= setTimeout(() => flush(name), DEBOUNCE_MS);
    });
  },
  setItem: (name, value) => {
    if (!synced(name)) return put(name, value);
    // A change to a store this person may not change stays on this screen; the server would refuse it.
    if (!mayWrite(granted ?? painted, name)) return;
    noticeSent(name);
    // While a save is on its way, going back to what was there before is a change to it.
    if (!inflight.has(name) && unchanged(name, value)) {
      // Nothing changed: drop any save waiting with an older value.
      clearTimeout(queued.get(name)?.timer);
      queued.delete(name);
      letGo(name);
      return;
    }
    waitToSend(name, value);
  },
  removeItem: (name) => {
    local()?.removeItem(name);
  },
};

/** Keeps this screen's changes and sends them in a moment, or once their store has opened. */
function waitToSend(name: string, value: string) {
  clearTimeout(queued.get(name)?.timer);
  const said = queued.get(name)?.said ?? new Set();
  noteDone(said);
  queued.set(name, { value, said, timer: loaded.has(name) ? setTimeout(() => flush(name), DEBOUNCE_MS) : undefined });
  keep(name, value);
}
