"use client";

import { toast } from "sonner";
import type { StateStorage } from "zustand/middleware";
import { api, APIError } from "@/lib/api/client";
import { canonical, mergeCopies, withNumbers, type Renumbering, type StoreCopy } from "@/lib/stores/merge-copies";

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
/** What the server holds, as this browser last saw or saved it, per store. */
const server = new Map<string, { version: number; data: StoreCopy }>();
/**
 * The copy this screen's changes are made on: what it loaded, then what it last saved. A save compares
 * with it to tell a change made here from a record that is only old. Kept with unsaved edits, so
 * another page can tell too.
 */
const base = new Map<string, StoreCopy>();
const queued = new Map<string, { value: string; timer: ReturnType<typeof setTimeout> }>();
/** Serialise sends per store: the next send waits for the current one to finish. */
const inflight = new Map<string, Promise<void>>();
/**
 * Stores that have finished loading. Until then a screen may already change the store's empty
 * starting state; that copy is neither kept nor sent, or it would be saved over the real records.
 */
const loaded = new Set<string>();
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
const PAGE = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
const unsavedKey = (name: string, page = PAGE) => `${name}:unsaved:${page}`;
const baseKey = (name: string, page = PAGE) => `${name}:base:${page}`;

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
let announce: (permissions: string[]) => void = () => {};
const permissionsKnown = new Promise<string[]>((resolve) => { announce = resolve; });

/** Called once the session is known, so stores load only what this person may see. */
export function setStorePermissions(permissions: string[]) {
  granted = permissions;
  announce(permissions);
}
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
  try {
    local()?.setItem(key, value);
  } catch {
    // Private mode or no room for it: an older copy would tell changes wrongly, so none is kept.
    local()?.removeItem(key);
  }
}

const parsed = (text: string | null): StoreCopy => {
  try {
    return JSON.parse(text ?? "null") as StoreCopy;
  } catch {
    return null;
  }
};

/** One page's unsaved edits: the store's value with them, and the copy they were made on. */
interface Unsaved { key: string; baseKey: string; text: string; value: StoreCopy; base: StoreCopy }

/** The unsaved edits every page of this browser left, oldest page first. */
function unsaved(name: string): Unsaved[] {
  const store = local();
  if (!store) return [];
  // Kept as one copy for the whole browser until December 2026: a flag, with the edits in the store's own copy.
  const flag = `${name}:unsaved`;
  const old = store.getItem(flag) === "1" ? [{ key: flag, baseKey: `${name}:base`, text: "1", value: parsed(store.getItem(name)), base: parsed(store.getItem(`${name}:base`)) }] : [];
  const pages = Array.from({ length: store.length }, (_, index) => store.key(index) ?? "").filter((key) => key.startsWith(`${flag}:`)).map((key) => key.slice(flag.length + 1)).sort();
  return [...old, ...pages.map((page) => {
    const text = store.getItem(unsavedKey(name, page)) ?? "";
    return { key: unsavedKey(name, page), baseKey: baseKey(name, page), text, value: parsed(text), base: parsed(store.getItem(baseKey(name, page))) };
  })].filter((edits) => edits.value);
}

const drop = (edits: Pick<Unsaved, "key" | "baseKey">) => {
  local()?.removeItem(edits.key);
  local()?.removeItem(edits.baseKey);
};

/** What this page has in localStorage as unsaved, per store. */
const keeping = new Map<string, string>();

function keep(name: string, value: string) {
  if (!keeping.has(name)) put(baseKey(name), JSON.stringify(base.get(name) ?? null));
  put(unsavedKey(name), value);
  if (local()?.getItem(unsavedKey(name)) === value) keeping.set(name, value);
  else letGo(name);
}

function letGo(name: string) {
  keeping.delete(name);
  drop({ key: unsavedKey(name), baseKey: baseKey(name) });
}

/** Another tab sent this page's edits (they are gone from localStorage): the next change is made on top of them. */
function noticeSent(name: string) {
  const text = keeping.get(name);
  if (text === undefined || !local() || local()?.getItem(unsavedKey(name)) !== null) return;
  base.set(name, parsed(text));
  keeping.delete(name);
}

/** What the browser last saw on the server, with every page's unsaved edits, for when the server cannot be reached. */
const withUnsaved = (name: string, copy: StoreCopy) => unsaved(name).reduce((data, edits) => mergeCopies(name, edits.base, edits.value!, data).data as StoreCopy, copy);

/** How each store's open screen takes new numbers, see `onRenumbered`. */
const screens = new Map<string, (changes: Renumbering[]) => void>();

/** Lets a store whose records are numbered here show the new number when one was already taken. */
export function onRenumbered<S extends object>(name: string, store: { setState: (change: (state: S) => S) => void }) {
  screens.set(name, (changes) => store.setState((state) => withNumbers(state, changes)));
}

const MAX_TRIES = 5;
/** A message about a record that is not as the person left it stays until they close it. */
const STAYS = { duration: Infinity, closeButton: true };

/**
 * Sends this browser's changes, on top of what the server holds: this screen's (`value`), and what
 * other pages left unsaved. When someone else saved first it reads their copy and tries again. `then`
 * says what the user sees after a clash.
 */
async function send(name: string, value: string | null, then = "Reload to see the latest."): Promise<void> {
  noticeSent(name);
  const mine = value === null ? null : parsed(value);
  const others = unsaved(name).filter((edits) => edits.key !== unsavedKey(name));
  const all = [...others, ...(mine ? [{ key: unsavedKey(name), value: mine, base: base.get(name) ?? null }] : [])].sort((a, b) => (a.key < b.key ? -1 : 1));
  try {
    for (let tries = 0; tries < MAX_TRIES; tries += 1) {
      const held = server.get(name) ?? await api<{ version: number; data: StoreCopy }>(`/workspace-state/${name}`);
      server.set(name, held);
      let data = held.data;
      const merges = all.map((edits) => {
        const merge = mergeCopies(name, edits.base, edits.value!, data);
        data = merge.data;
        return { ...merge, own: edits.value === mine };
      });
      if (merges.some((merge) => merge.changed)) {
        try {
          server.set(name, await api<{ version: number; data: StoreCopy }>(`/workspace-state/${name}`, {
            method: "PUT",
            body: JSON.stringify({ data, expected_version: held.version }),
          }));
        } catch (error) {
          if (!(error instanceof APIError && error.code === "version_conflict")) throw error;
          server.delete(name);
          continue;
        }
      }
      if (merges.some((merge) => merge.clash)) toast.error(`Someone else changed this just now. ${then}`);
      for (const customer of merges.flatMap((merge) => merge.refused)) toast.error(`${customer} already has a renewal, so the second one was not added. ${then}`, STAYS);
      for (const { from, to } of merges.flatMap((merge) => merge.renumberings)) toast.warning(`${from} was already taken. Yours is now ${to}.`, STAYS);
      // The server's copy has others' changes too, and keeps a customer's erased details out.
      put(name, JSON.stringify(server.get(name)?.data));
      // A tab still open may have added to its edits meanwhile: those stay, for the next save.
      for (const edits of others) if (local()?.getItem(edits.key) === edits.text) drop(edits);
      if (!mine) return;
      const numbers = merges.filter((merge) => merge.own).flatMap((merge) => merge.renumberings);
      base.set(name, withNumbers(mine, numbers));
      const next = queued.get(name)?.value;
      letGo(name);
      if (next !== undefined) keep(name, next);
      if (numbers.length) screens.get(name)?.(numbers);
      return;
    }
  } catch {
    /* The server could not be reached or refused: the edits are kept, for the next save or load. */
  }
}

function flush(name: string) {
  const entry = queued.get(name);
  queued.delete(name);
  if (!entry) return;
  // Wait for any in-flight send to finish before starting the next one.
  const previous = inflight.get(name) ?? Promise.resolve();
  const next = previous.then(() => send(name, entry.value));
  inflight.set(name, next);
  void next.finally(() => { if (inflight.get(name) === next) inflight.delete(name); });
}

/** Drops this browser's copy of a store and every unsaved edit to it. */
function forget(name: string) {
  for (const edits of unsaved(name)) drop(edits);
  local()?.removeItem(name);
  letGo(name);
}

/** The store's stored value: the server's copy, with this browser's unsaved edits, which are sent first. */
async function load(name: string): Promise<string | null> {
  const cached = parsed(local()?.getItem(name) ?? null);
  const show = (copy: StoreCopy) => {
    base.set(name, copy);
    return copy && JSON.stringify(copy);
  };
  // Not this person's workspace: forget any copy this browser kept from before, and show nothing.
  if (!mayRead(await permissionsKnown, name)) {
    forget(name);
    return null;
  }
  let doc: { version: number; data: StoreCopy };
  try {
    doc = await api(`/workspace-state/${name}`);
  } catch (error) {
    if (error instanceof APIError && error.status === 403) {
      forget(name);
      return null;
    }
    return show(withUnsaved(name, cached));
  }
  server.set(name, { version: doc.version, data: doc.data });
  // Edits to a store this person may not change (any more) would be refused.
  if (!mayWrite(granted, name)) {
    if (doc.data) put(name, JSON.stringify(doc.data));
    return show(doc.data);
  }
  // What only this browser has: edits from before, or a whole store the server never got.
  const left = unsaved(name).length > 0;
  if (left || (cached && !doc.data)) {
    await send(name, left ? null : JSON.stringify(cached), "Showing the latest.");
    const latest = server.get(name)?.data ?? doc.data;
    if (!latest && !left) return JSON.stringify(cached);
    return show(withUnsaved(name, latest));
  }
  if (doc.data) put(name, JSON.stringify(doc.data));
  return show(doc.data);
}

/** True while any synced store holds edits the server has not taken yet. */
export function hasUnsavedStores() {
  return [...SYNCED_STORES].some((name) => queued.has(name) || ((granted === null || mayWrite(granted, name)) && unsaved(name).length > 0));
}

/**
 * Forgets this browser's copies of the synced stores. The copies are not keyed by company, so they
 * must go when the session moves to another company, or the next load would send one company's copy
 * to the other.
 */
export function forgetStoreCopies() {
  for (const name of SYNCED_STORES) forget(name);
}

export const workspaceStorage: StateStorage = {
  getItem: (name) => {
    // On the server there is no browser copy and no session, so the store starts empty and loads in the browser.
    if (typeof window === "undefined") return null;
    if (!synced(name)) return local()?.getItem(name) ?? null;
    return load(name).finally(() => loaded.add(name));
  },
  setItem: (name, value) => {
    if (!synced(name)) return put(name, value);
    // A change to a store this person may not change stays on this screen; the server would refuse it.
    if (!loaded.has(name) || !mayWrite(granted, name)) return;
    noticeSent(name);
    const waiting = queued.get(name);
    if (waiting) clearTimeout(waiting.timer);
    // While a save is on its way, going back to what was there before is a change to it.
    if (!inflight.has(name) && unchanged(name, value)) {
      // Nothing changed: drop any save waiting with an older value.
      queued.delete(name);
      letGo(name);
      return;
    }
    keep(name, value);
    queued.set(name, { value, timer: setTimeout(() => flush(name), DEBOUNCE_MS) });
  },
  removeItem: (name) => {
    local()?.removeItem(name);
  },
};
