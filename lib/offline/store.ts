"use client";

import { belongsTo, recordKey, type QueueItem, type RecordKind } from "./core";

/**
 * The device copy for offline use, in IndexedDB. One database for this browser, every row keyed by
 * scope (company + person), and the whole database deleted on sign-out, on an expired session (but
 * for changes not sent yet) and when the company changes. Only what the API already returned to this person is written here, and
 * never a token: the session stays in its httpOnly cookies.
 *
 * public/sw.js opens the same database for background sync; keep DB_NAME, DB_VERSION and the two
 * stores in step with it.
 */
export const DB_NAME = "janus-offline";
const DB_VERSION = 1;
/** The scope this browser's offline copy belongs to (not a secret: two numbers). */
export const SCOPE_POINTER = "janus.offline.scope";
/** Where the installed app opens: the last workspace home this person used here. */
export const HOME_POINTER = "janus.pwa.home";

export interface StoredRecord<T = unknown> {
  key: string;
  scope: string;
  kind: RecordKind;
  id: string;
  data: T;
  savedAt: number;
}

export interface ListsMeta {
  updatedAt: number;
  userName: string;
  companyName: string;
  timeZone: string;
  /** Whether this person may change leads and tasks (leads:write); the server checks again on send. */
  canWrite: boolean;
}

let opening: Promise<IDBDatabase> | null = null;

function supported() {
  return typeof indexedDB !== "undefined";
}

function openDb(): Promise<IDBDatabase> {
  if (!supported()) return Promise.reject(new Error("This browser cannot keep data offline."));
  opening ??= new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains("records")) db.createObjectStore("records", { keyPath: "key" }).createIndex("scope", "scope");
      if (!db.objectStoreNames.contains("queue")) db.createObjectStore("queue", { keyPath: "key" }).createIndex("scope", "scope");
    };
    request.onsuccess = () => {
      const db = request.result;
      // Another tab is wiping the copy (sign-out): let it.
      db.onversionchange = () => { db.close(); opening = null; };
      resolve(db);
    };
    request.onerror = () => { opening = null; reject(request.error); };
    request.onblocked = () => { opening = null; reject(new Error("Offline copy is busy in another tab.")); };
  });
  return opening;
}

function done(tx: IDBTransaction) {
  return new Promise<void>((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}

function all<T>(request: IDBRequest): Promise<T[]> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result as T[]);
    request.onerror = () => reject(request.error);
  });
}

/** Every record of one kind for this scope. */
export async function readRecords<T>(scope: string, kind: RecordKind): Promise<T[]> {
  const db = await openDb();
  const rows = await all<StoredRecord<T>>(db.transaction("records").objectStore("records").index("scope").getAll(scope));
  return rows.filter((row) => row.kind === kind && belongsTo(row.key, scope)).map((row) => row.data);
}

export async function readRecord<T>(scope: string, kind: RecordKind, id: string): Promise<T | undefined> {
  const db = await openDb();
  const row = await new Promise<StoredRecord<T> | undefined>((resolve, reject) => {
    const request = db.transaction("records").objectStore("records").get(recordKey(scope, kind, id));
    request.onsuccess = () => resolve(request.result as StoredRecord<T> | undefined);
    request.onerror = () => reject(request.error);
  });
  return row && row.scope === scope ? row.data : undefined;
}

/** Writes records; with `replace`, the kind's earlier records for this scope go first (a fresh list). */
export async function writeRecords<T>(scope: string, kind: RecordKind, rows: Array<{ id: string; data: T }>, replace = false) {
  const db = await openDb();
  const tx = db.transaction("records", "readwrite");
  const store = tx.objectStore("records");
  const now = Date.now();
  const put = () => { for (const row of rows) store.put({ key: recordKey(scope, kind, row.id), scope, kind, id: row.id, data: row.data, savedAt: now } satisfies StoredRecord<T>); };
  if (replace) {
    // In the request's own callback, so the transaction stays open in every browser.
    const request = store.index("scope").getAll(scope);
    request.onsuccess = () => {
      for (const row of request.result as StoredRecord[]) if (row.kind === kind) store.delete(row.key);
      put();
    };
  } else put();
  await done(tx);
}

export async function readQueue(scope: string): Promise<QueueItem[]> {
  const db = await openDb();
  const rows = await all<QueueItem>(db.transaction("queue").objectStore("queue").index("scope").getAll(scope));
  return rows.filter((row) => row.scope === scope);
}

export async function writeChange(item: QueueItem) {
  const db = await openDb();
  const tx = db.transaction("queue", "readwrite");
  tx.objectStore("queue").put(item);
  await done(tx);
  announce();
}

/** Queues a new change once: a change already queued under this key (a second tap) is left as it is. */
export async function addChange(item: QueueItem) {
  const db = await openDb();
  const tx = db.transaction("queue", "readwrite");
  const store = tx.objectStore("queue");
  const queued = store.count(item.key);
  queued.onsuccess = () => { if (!queued.result) store.add(item); };
  await done(tx);
  announce();
}

export async function deleteChange(key: string) {
  const db = await openDb();
  const tx = db.transaction("queue", "readwrite");
  tx.objectStore("queue").delete(key);
  await done(tx);
  announce();
}

/** Tells this tab's offline screens to re-read. */
export const OFFLINE_CHANGED = "janus-offline-changed";
export function announce() {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(OFFLINE_CHANGED));
}

export function readPointer(): string | null {
  try { return window.localStorage.getItem(SCOPE_POINTER); } catch { return null; }
}

export function writePointer(scope: string) {
  try { window.localStorage.setItem(SCOPE_POINTER, scope); } catch { /* private mode: nothing persists anyway */ }
}

/**
 * Deletes everything kept for offline use in this browser: the IndexedDB copy and queue, the
 * service worker's caches (they hold only the app's own files, but go too), and the pointers.
 * Called on sign-out and a company switch; an expired session goes through `endOffline`.
 */
export async function wipeOffline() {
  try { window.localStorage.removeItem(SCOPE_POINTER); window.localStorage.removeItem(HOME_POINTER); } catch { /* private mode */ }
  const pending = opening;
  opening = null;
  if (pending) await pending.then((db) => db.close()).catch(() => undefined);
  if (supported()) {
    await new Promise<void>((resolve) => {
      const request = indexedDB.deleteDatabase(DB_NAME);
      request.onsuccess = () => resolve();
      request.onerror = () => resolve();
      // Another tab still holds it open; it closes on versionchange and the delete then finishes.
      request.onblocked = () => resolve();
    });
  }
  if (typeof caches !== "undefined") {
    const names = await caches.keys().catch(() => [] as string[]);
    await Promise.all(names.filter((name) => name.startsWith("janus-")).map((name) => caches.delete(name).catch(() => false)));
  }
  // The honest "You're offline" page (no one's data in it) is stored again straight away.
  try { navigator.serviceWorker?.controller?.postMessage({ type: "janus-warm" }); } catch { /* no worker */ }
  announce();
}

/** The changes this browser still has to send, or that need the person, whoever's they are. */
export async function queuedChanges(): Promise<QueueItem[]> {
  const scope = readPointer();
  if (!scope) return [];
  return (await readQueue(scope).catch(() => [])).filter((item) => item.status !== "synced");
}

/**
 * The session ended by itself: the copy goes, but changes not sent yet wait here for the same person
 * to sign in again. Anyone else signing in wipes them (components/pwa/pwa-runtime.tsx).
 */
export async function endOffline() {
  if (!(await queuedChanges()).length) return wipeOffline();
  try { window.localStorage.removeItem(HOME_POINTER); } catch { /* private mode */ }
  const db = await openDb();
  const tx = db.transaction("records", "readwrite");
  tx.objectStore("records").clear();
  await done(tx);
  announce();
}
