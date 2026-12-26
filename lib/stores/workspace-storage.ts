"use client";

import { toast } from "sonner";
import type { StateStorage } from "zustand/middleware";
import { api, APIError } from "@/lib/api/client";
import { canonical, mergeCopies, type StoreCopy } from "@/lib/stores/merge-copies";

/**
 * Saves the operational stores on the server, one document per store and company (the backend's
 * workspace_state table). The browser keeps a copy in localStorage so a screen still works when the
 * server cannot be reached.
 *
 * Every save names the version it was based on. If someone else saved first, now or while this
 * browser was offline, only what changed here is put on top of their copy (merge-copies.ts); a record
 * both changed stays as they saved it, and the user is told.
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
 * with it to tell a change made here from a record that is only old. Kept with unsaved edits, so the
 * next load can tell too.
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
const dirtyKey = (name: string) => `${name}:unsaved`;
const baseKey = (name: string) => `${name}:base`;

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
const WRITE: Record<string, string> = {
  "janus.finance.v1": "billing:manage",
  "janus.period-lock.v1": "billing:manage",
  "janus.vendors.v1": "stock:adjust",
  "janus.operations.v1": "stock:adjust",
  "janus.projects.v1": "projects:manage",
  "janus.renewals.v1": "leads:read_team",
  "janus.feedback.v1": "leads:read_team",
  "janus.workflow-rules.v1": "settings:manage",
  "janus.it.v1": "it:manage",
  "janus.record-documents.v1": "settings:manage",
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
const mayWrite = (permissions: string[] | null, name: string) => permissions !== null && holds(permissions, WRITE[name] ?? "*");

function local(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function setDirty(name: string, dirty: boolean) {
  try {
    if (dirty) local()?.setItem(dirtyKey(name), "1");
    else {
      local()?.removeItem(dirtyKey(name));
      local()?.removeItem(baseKey(name));
    }
  } catch {
    /* private mode: the flag is simply not kept */
  }
}

/** Takes `copy` as what this screen's changes are made on, and keeps it while some are unsaved. */
function setBase(name: string, copy: StoreCopy) {
  base.set(name, copy);
  if (isDirty(name)) keepBase(name);
}

function keepBase(name: string) {
  try {
    local()?.setItem(baseKey(name), JSON.stringify(base.get(name) ?? null));
  } catch {
    // No room for it: an older one would tell changes wrongly, so none is kept.
    local()?.removeItem(baseKey(name));
  }
}

function keptBase(name: string): StoreCopy {
  try {
    return JSON.parse(local()?.getItem(baseKey(name)) ?? "null") as StoreCopy;
  } catch {
    return null;
  }
}

function isDirty(name: string) {
  try {
    return local()?.getItem(dirtyKey(name)) === "1";
  } catch {
    return false;
  }
}

const MAX_TRIES = 5;

/**
 * Sends one save: this screen's changes, on top of what the server holds. When someone else saved
 * first it reads their copy and tries again. `then` says what the user sees after a clash.
 */
async function send(name: string, value: string, then = "Reload to see the latest."): Promise<void> {
  const mine = JSON.parse(value) as Record<string, unknown>;
  try {
    for (let tries = 0; tries < MAX_TRIES; tries += 1) {
      const held = server.get(name) ?? await api<{ version: number; data: StoreCopy }>(`/workspace-state/${name}`);
      server.set(name, held);
      const { data, changed, clash } = mergeCopies(name, base.get(name) ?? null, mine, held.data);
      if (changed) {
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
      if (clash) toast.error(`Someone else changed this just now. ${then}`);
      setBase(name, mine);
      if (queued.has(name)) return;
      setDirty(name, false);
      // The server's copy has others' changes too, and keeps a customer's erased details out.
      const saved = server.get(name)?.data;
      if (canonical(saved) !== canonical(mine)) {
        try {
          local()?.setItem(name, JSON.stringify(saved));
        } catch {
          /* private mode: nothing was kept */
        }
      }
      return;
    }
  } catch {
    /* The server could not be reached or refused: the edit is kept, for the next save or load. */
  }
  setDirty(name, true);
  keepBase(name);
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

/** The store's stored value: the server copy when it is newer, or this browser's unsaved edits. */
async function load(name: string): Promise<string | null> {
  const cached = local()?.getItem(name) ?? null;
  let doc: { version: number; data: StoreCopy };
  if (!mayRead(await permissionsKnown, name)) {
    // Not this person's workspace: forget any copy this browser kept from before, and show nothing.
    try {
      local()?.removeItem(name);
      setDirty(name, false);
    } catch {
      /* private mode: nothing was kept */
    }
    return null;
  }
  try {
    doc = await api(`/workspace-state/${name}`);
  } catch (error) {
    // Not this person's workspace: forget any copy this browser kept from before, and show nothing.
    if (error instanceof APIError && error.status === 403) {
      try {
        local()?.removeItem(name);
        setDirty(name, false);
      } catch {
        /* private mode: nothing was kept */
      }
      return null;
    }
    base.set(name, isDirty(name) ? keptBase(name) : cached ? (JSON.parse(cached) as StoreCopy) : null);
    return cached;
  }
  server.set(name, { version: doc.version, data: doc.data });
  if (cached && (isDirty(name) || doc.data === null)) {
    // Unsaved edits from before: send them now, on top of what others saved since.
    base.set(name, isDirty(name) ? keptBase(name) : null);
    await send(name, cached, "Showing the latest.");
    const shown = local()?.getItem(name) ?? cached;
    if (!isDirty(name)) base.set(name, JSON.parse(shown) as StoreCopy);
    return shown;
  }
  base.set(name, doc.data);
  if (doc.data === null) return null;
  const fresh = JSON.stringify(doc.data);
  try {
    local()?.setItem(name, fresh);
  } catch {
    /* private mode: the server copy is still used for this load */
  }
  return fresh;
}

/** True while any synced store holds edits the server has not taken yet. */
export function hasUnsavedStores() {
  return [...SYNCED_STORES].some((name) => isDirty(name) || queued.has(name));
}

/**
 * Forgets this browser's copies of the synced stores. The copies are not keyed by company, so they
 * must go when the session moves to another company, or the next load would send one company's copy
 * to the other.
 */
export function forgetStoreCopies() {
  for (const name of SYNCED_STORES) {
    try {
      local()?.removeItem(name);
      setDirty(name, false);
    } catch {
      /* private mode: nothing was kept */
    }
  }
}

export const workspaceStorage: StateStorage = {
  getItem: (name) => {
    // On the server there is no browser copy and no session, so the store starts empty and loads in the browser.
    if (typeof window === "undefined") return null;
    if (!synced(name)) return local()?.getItem(name) ?? null;
    return load(name).finally(() => loaded.add(name));
  },
  setItem: (name, value) => {
    if (synced(name) && !loaded.has(name)) return;
    try {
      local()?.setItem(name, value);
    } catch {
      /* private mode: the value is kept in memory only */
    }
    if (!synced(name)) return;
    // A change to a store this person may not change stays on this screen; the server would refuse it.
    if (!mayWrite(granted, name)) return;
    // While a save is on its way, going back to what was there before is a change to it.
    if (!inflight.has(name) && unchanged(name, value)) {
      // Nothing changed: drop any save waiting with an older value.
      const waiting = queued.get(name);
      if (waiting) clearTimeout(waiting.timer);
      queued.delete(name);
      setDirty(name, false);
      return;
    }
    if (!isDirty(name)) {
      setDirty(name, true);
      keepBase(name);
    }
    const pending = queued.get(name);
    if (pending) clearTimeout(pending.timer);
    queued.set(name, { value, timer: setTimeout(() => flush(name), DEBOUNCE_MS) });
  },
  removeItem: (name) => {
    local()?.removeItem(name);
  },
};
