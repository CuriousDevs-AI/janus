"use client";

import type { StateStorage } from "zustand/middleware";
import { OWNER_KEY, PAGE, TENANT_KEY } from "@/lib/stores/workspace-storage";

/**
 * The browser's copies of HR's records, each under its company's own key (`<name>:of:<company>`). A
 * browser may hold records its company's server never got (hr-server-sync.ts uploads those once), so a
 * page reads and writes only its own company's: another's are neither shown, uploaded nor replaced, and
 * are there again when that company is opened.
 */

const HR_KEY = /^(janus\.hr-(?:career|document-centre|engage|import|lifecycle|operations|org|people)[^:]*)(?::of:([^:]+))?(:aside\d)?$/;
/** HR's Engage posts are saved nowhere but in the browser, so no copy of them is ever only a copy. */
const ENGAGE = "janus.hr-engage";
/** Copies from before they had a company, with the one the browser was last in, if noted: ":of:unknown-12". */
const UNKNOWN = "unknown";
/** Set while everything in a company's copies is on its server. Without it they may never have been uploaded. */
const SAVED = "janus.hr-saved";
const savedKey = (company: string) => `${SAVED}:of:${company}`;

const local = () => {
  try { return typeof window === "undefined" ? null : window.localStorage; } catch { return null; }
};
const keys = () => {
  const store = local();
  return store ? Array.from({ length: store.length }, (_, index) => store.key(index) ?? "") : [];
};

/** The copies under one ending: a company's (":of:12"), those set aside for its HR (":of:12:aside1"), or the old ones (""). */
const copies = (ending: string) => keys().filter((key) => HR_KEY.test(key) && key === HR_KEY.exec(key)![1] + ending);

/** The same without Engage, which is never uploaded and so never set aside for HR. */
const records = (ending: string) => copies(ending).filter((key) => !key.startsWith(ENGAGE));

const asides = (company: string) => Array.from({ length: 9 }, (_, index) => `:of:${company}:aside${index + 1}`);

/** Renames copies. The old key goes first, as a full browser has no room for both. */
function move(from: string[], to: string) {
  const store = local();
  for (const key of from) {
    const value = store?.getItem(key) ?? "";
    store?.removeItem(key);
    try {
      store?.setItem(HR_KEY.exec(key)![1] + to, value);
    } catch (error) {
      store?.setItem(key, value);
      throw error;
    }
  }
}

/** Sets copies aside in the first free place, unless the same ones already are. False when there is none. */
function setAside(from: string[], places: string[]): boolean {
  const store = local();
  const same = places.some((place) => from.every((key) => store?.getItem(HR_KEY.exec(key)![1] + place) === store?.getItem(key)));
  const free = places.find((place) => !copies(place).length);
  if (same) for (const key of from) store?.removeItem(key);
  else if (free) move(from, free);
  return same || Boolean(free);
}

/** Until 27 December 2026 the copies had no company. Whose they are is settled once the session is known (`openHr`). */
function nameOldCopies() {
  const store = local();
  const old = copies("");
  if (!store || !old.length) return;
  if (store.getItem(SAVED)) for (const key of old) if (!key.startsWith(ENGAGE)) store.removeItem(key);
  store.removeItem(SAVED);
  const tenant = store.getItem(TENANT_KEY);
  const owner = store.getItem(OWNER_KEY)?.split(":")[0] ?? tenant;
  const label = tenant && tenant === owner ? `${UNKNOWN}-${tenant}` : UNKNOWN;
  // At once, while the last company is still noted: by the next page the browser may be in another.
  setAside(copies(""), [`:of:${label}`, ...asides(label)]);
}
try { nameOldCopies(); } catch { /* no room for a second copy: tried again on the next page */ }

/** The company whose copies this page shows; null when it could not tell, undefined until a store asks. */
let company: string | null | undefined;
/** Set once this page's session is over or in another company: nothing more is written. */
let closed = false;

/** The company this browser is in, unless this tab was last in another one. */
function readCompany() {
  const last = local()?.getItem(TENANT_KEY) ?? null;
  try {
    const session = JSON.parse(window.sessionStorage.getItem("janus.session.v1") ?? "null") as { tenant?: { id?: string } } | null;
    return session?.tenant?.id && session.tenant.id !== last ? null : last;
  } catch {
    return last;
  }
}

/** Where the HR stores keep their copy (zustand persist). */
export const hrStorage: StateStorage = {
  getItem: (name) => {
    if (company === undefined && typeof window !== "undefined") company = readCompany();
    return company ? local()?.getItem(`${name}:of:${company}`) ?? null : null;
  },
  setItem: (name, value) => {
    if (company && !closed) local()?.setItem(`${name}:of:${company}`, value);
  },
  removeItem: (name) => { if (company) local()?.removeItem(`${name}:of:${company}`); },
};

let announce: (owner: string) => void = () => {};
/** Who the session is for ("<company>:<person>"), once known. */
export const hrSession = new Promise<string>((resolve) => { announce = resolve; });

/** Old copies are this company's when it is the person's only one, and the browser was last in it. True when there were any. */
function settleOldCopies(tenant: string): boolean {
  const label = `${UNKNOWN}-${tenant}`;
  const from = [`:of:${label}`, ...asides(label)].filter((place) => copies(place).length);
  for (const place of from) setAside(copies(place), [`:of:${tenant}`, ...asides(tenant)]);
  return from.length > 0 && !from.some((place) => copies(place).length);
}

/**
 * The session is known; `only` says it is the person's one company. Returns true when the page must
 * reload, as its HR stores opened for another company, or without the copies that are now this one's.
 */
export function openHr(owner: string, only: boolean): boolean {
  const tenant = owner.split(":")[0];
  let settled = false;
  try { settled = only && settleOldCopies(tenant); } catch { /* no room: they stay unknown */ }
  if (settled && company !== undefined) {
    closeHr();
    return true;
  }
  if (company !== undefined && company !== tenant && (company || copies(`:of:${tenant}`).length)) {
    closeHr();
    // Had the company not been noted (no room), the next page would open the same: HR then stays shut here.
    return local()?.getItem(TENANT_KEY) === tenant;
  }
  company = tenant;
  announce(owner);
  return false;
}

/** Janus cannot be reached: the page works on as its last known person. What it shows stays as it opened. */
export const openHrOffline = (owner: string) => announce(owner);

export function closeHr() {
  closed = true;
}

/**
 * Changes to HR records the server has not taken, under the same kind of key as the workspace stores'
 * unsaved edits: signing out asks about them, a session that ends keeps them for its person, and each
 * company's wait for it (workspace-storage.ts, lib/auth/leave-browser.ts).
 */
const editsOf = (owner: string) => `janus.hr-records:edits:${owner}:`;
/** Keeps this page's unsaved changes; null when there are none. False when the browser has no room. */
export function keepHrEdits(owner: string, edits: object | null): boolean {
  if (closed) return false;
  try {
    if (edits) local()?.setItem(editsOf(owner) + PAGE, JSON.stringify(edits));
    else local()?.removeItem(editsOf(owner) + PAGE);
    return true;
  } catch {
    // What is there is from before the last change.
    local()?.removeItem(editsOf(owner) + PAGE);
    return false;
  }
}
/** What other pages of this person left unsaved in this company, by key, oldest first. */
export const otherHrEdits = (owner: string) => keys().filter((key) => key.startsWith(editsOf(owner)) && !key.endsWith(`:${PAGE}`)).sort().map((key) => ({ text: local()?.getItem(key) ?? "null", drop: () => local()?.removeItem(key) }));

let saving: Promise<unknown> = Promise.resolve();
/** HR saves on their way, for signing out to wait for. */
export const hrSaving = () => saving;
export function trackHrSave(save: Promise<unknown>) {
  saving = Promise.all([saving, save]);
}

export const hrSaved = () => Boolean(company && local()?.getItem(savedKey(company)));
export function markHrSaved(saved: boolean) {
  if (!company || closed) return;
  try { if (saved) local()?.setItem(savedKey(company), "1"); else local()?.removeItem(savedKey(company)); } catch { /* full: the copies then stay at sign-out */ }
}

/** Someone who is not HR opened HR: records only this browser may have wait for this company's HR to upload. */
export function setHrAside() {
  if (company && !setAside(records(`:of:${company}`), asides(company))) throw new Error("this browser has no room to keep the HR records already in it");
}

/** Puts back what was set aside for this company's HR. True when there was any. */
export function takeHrBack(): boolean {
  const waiting = company && asides(company).find((place) => records(place).length);
  if (!waiting || (records(`:of:${company}`).length && !hrSaved())) return false;
  markHrSaved(false);
  for (const key of records(`:of:${company}`)) local()?.removeItem(key);
  move(records(waiting), `:of:${company}`);
  return true;
}

/** Each set of old records whose company nobody can tell, by its ending. */
export const unknownHr = () => [...new Set(keys().map((key) => HR_KEY.exec(key)).filter((found) => found?.[2]?.startsWith(UNKNOWN)).map((found) => `:of:${found![2]}${found![3] ?? ""}`))].filter((place) => records(place).length);
/** One store's copy in such a set, as zustand persist wrote it. */
export const readUnknownHr = (place: string, name: string) => local()?.getItem(name + place) ?? null;
/** The set turned out to be this company's, and its server has it all: only the Engage posts are still worth keeping. */
export function dropUnknownHr(place: string) {
  for (const key of records(place)) local()?.removeItem(key);
  if (company) setAside(copies(place), [`:of:${company}`]);
}

/** Whether an HR key holds what its company's server may not have, so it must not be removed. */
export function hrOnlyHere(key: string) {
  const [, name, of, aside] = HR_KEY.exec(key) ?? [];
  return Boolean(name) && (name.startsWith(ENGAGE) || !of || Boolean(aside) || !local()?.getItem(savedKey(of)));
}
