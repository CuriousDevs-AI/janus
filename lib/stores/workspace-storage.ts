"use client";

import { toast } from "sonner";
import type { StateStorage } from "zustand/middleware";
import { api, APIError } from "@/lib/api/client";

/**
 * Saves the operational stores on the server, one document per store and company (the backend's
 * workspace_state table). The browser keeps a copy in localStorage so a screen still works when the
 * server cannot be reached.
 *
 * Every save names the version it was based on. If someone else saved first, the server refuses it
 * with a version conflict, and this browser keeps its own edits and asks the user what to do, rather
 * than overwriting newer data or quietly dropping its own.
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
/** The server version this browser last saw or saved, per store. */
const knownVersion = new Map<string, number>();
const queued = new Map<string, { value: string; timer: ReturnType<typeof setTimeout> }>();
/** Serialise sends per store: the next send waits for the current one to finish. */
const inflight = new Map<string, Promise<boolean>>();
/**
 * Stores that have finished loading. Until then a screen may already change the store's empty
 * starting state; that copy is neither kept nor sent, or it would be saved over the real records.
 */
const loaded = new Set<string>();
/**
 * What the server holds for each store, in a key-order-free form. Screens often set a store to what it
 * already holds as they open; that is not a change, and sending it would make two people viewing the
 * same page refuse each other's saves.
 */
const serverCopy = new Map<string, string>();
function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value as Record<string, unknown>).sort().map((key) => `${JSON.stringify(key)}:${canonical((value as Record<string, unknown>)[key])}`).join(",")}}`;
  }
  return JSON.stringify(value) ?? "null";
}
const sameAsServer = (name: string, value: string) => {
  try {
    return serverCopy.get(name) === canonical(JSON.parse(value));
  } catch {
    return false;
  }
};
const dirtyKey = (name: string) => `${name}:unsaved`;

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
    else local()?.removeItem(dirtyKey(name));
  } catch {
    /* private mode: the flag is simply not kept */
  }
}

function isDirty(name: string) {
  try {
    return local()?.getItem(dirtyKey(name)) === "1";
  } catch {
    return false;
  }
}

/** Sends one save. Returns false when the server refused it because someone else saved first. */
async function send(name: string, value: string): Promise<boolean> {
  const expected_version = knownVersion.get(name) ?? 0;
  try {
    const saved = await api<{ version: number; data: unknown }>(`/workspace-state/${name}`, {
      method: "PUT",
      body: JSON.stringify({ data: JSON.parse(value), expected_version }),
    });
    knownVersion.set(name, saved.version);
    serverCopy.set(name, canonical(saved.data));
    setDirty(name, false);
    // The server keeps a customer's erased details out of a save, so this browser's copy loses them too.
    if (!queued.has(name) && serverCopy.get(name) !== canonical(JSON.parse(value))) {
      try {
        local()?.setItem(name, JSON.stringify(saved.data));
      } catch {
        /* private mode: nothing was kept */
      }
    }
    return true;
  } catch (error) {
    if (error instanceof APIError && error.code === "version_conflict") {
      // Someone saved first. Fetch the latest to see if it matches or to adopt its version.
      let latest: { version: number; data: unknown } | null = null;
      try {
        latest = await api<{ version: number; data: unknown }>(`/workspace-state/${name}`);
      } catch {
        /* the server could not be checked: keep local edits for next time */
      }
      if (latest) {
        // If they saved exactly what we were sending, there is nothing to resolve.
        if (canonical(latest.data) === canonical(JSON.parse(value))) {
          knownVersion.set(name, latest.version);
          serverCopy.set(name, canonical(latest.data));
          setDirty(name, false);
          return true;
        }
        // Accept the server's version so our next save goes through, then retry
        // with the local value. This preserves the user's edits instead of discarding them.
        knownVersion.set(name, latest.version);
        serverCopy.set(name, canonical(latest.data));
      }
      setDirty(name, true);
      toast.warning("Someone else saved changes to this workspace. Your edits are being merged.", { duration: 4000 });
      // Re-queue the local value so it is saved on top of the latest server version.
      const pending = queued.get(name);
      if (pending) clearTimeout(pending.timer);
      queued.set(name, { value, timer: setTimeout(() => flush(name), DEBOUNCE_MS) });
      return false;
    }
    // The server could not be reached: keep the edit, and send it again on the next save or load.
    setDirty(name, true);
    return false;
  }
}

function flush(name: string) {
  const entry = queued.get(name);
  queued.delete(name);
  if (!entry) return;
  // Wait for any in-flight send to finish before starting the next one.
  const previous = inflight.get(name) ?? Promise.resolve(true);
  const next = previous.then(() => send(name, entry.value));
  inflight.set(name, next);
  void next.finally(() => { if (inflight.get(name) === next) inflight.delete(name); });
}

/** The store's stored value: the server copy when it is newer, or this browser's unsaved edits. */
async function load(name: string): Promise<string | null> {
  const cached = local()?.getItem(name) ?? null;
  let doc: { version: number; data: Record<string, unknown> | null };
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
    return cached;
  }
  knownVersion.set(name, doc.version);
  if (isDirty(name) && cached) {
    // Unsaved edits from before: send them now. A refusal keeps them and warns the user.
    await send(name, cached);
    return local()?.getItem(name) ?? cached;
  }
  if (doc.data === null) {
    if (cached) await send(name, cached);
    return local()?.getItem(name) ?? cached;
  }
  const fresh = JSON.stringify(doc.data);
  serverCopy.set(name, canonical(doc.data));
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
      local()?.removeItem(dirtyKey(name));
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
    if (sameAsServer(name, value)) {
      // Nothing changed: drop any save waiting with an older value.
      const waiting = queued.get(name);
      if (waiting) clearTimeout(waiting.timer);
      queued.delete(name);
      setDirty(name, false);
      return;
    }
    setDirty(name, true);
    const pending = queued.get(name);
    if (pending) clearTimeout(pending.timer);
    queued.set(name, { value, timer: setTimeout(() => flush(name), DEBOUNCE_MS) });
  },
  removeItem: (name) => {
    local()?.removeItem(name);
  },
};
