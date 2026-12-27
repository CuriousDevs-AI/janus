"use client";

import { queuedChanges, endOffline, wipeOffline } from "@/lib/offline/store";
import { flushBeforeLeaving, setOfflineScope } from "@/lib/offline/sync";
import { browserHasUnsaved, closeStores, isUnsavedKey, OWNER_KEY, sendUnsaved, TENANT_KEY, trimUnsaved } from "@/lib/stores/workspace-storage";
import { closeHr, hrOnlyHere, hrSaving } from "@/lib/stores/hr-browser";

/**
 * What stays in this browser when someone's session here ends: their choices of how Janus looks, and
 * what exists nowhere else (`ONLY_HERE`). Copies of what the server has go. Work Janus has not taken yet is not thrown away unsaid: signing out asks
 * first, and a session that ends by itself keeps it for the same person's next sign-in.
 */

/** How the app looks and lists are laid out on this device. */
const PREFERENCE = /^janus[.:](account\.appearance|ws\.[^.]+\.(appearance|favorites)|sidebar|(leads|deals|customers|products):|pwa\.banner|workflow-(big|layout)|chat\.customer\.hidden|ai-model\.|team\.announcement-seen|hr-older-told)/;
/**
 * What people entered that only this browser can show again, so removing it would lose it: their status
 * under their name (the server keeps its words, but no screen reads them back), and the preview's list
 * of companies, which the names of its saved keys depend on. HR's records say so themselves (`hrOnlyHere`).
 */
const ONLY_HERE = /^janus\.(user-profile|companies|company-active)/;
/** Kept in step with the offline copy, by lib/offline/store.ts. */
const OFFLINE = /^janus\.(offline\.scope|pwa\.home)$/;

/** Removes what this browser keeps of a person's and company's records; `keep` names what else stays. */
export function clearRecords(keep: (key: string) => boolean) {
  const store = window.localStorage;
  const keys = Array.from({ length: store.length }, (_, index) => store.key(index) ?? "");
  const stays = [PREFERENCE, ONLY_HERE, OFFLINE];
  // Asked of all before any goes: whether one is unsaved can depend on another.
  const gone = keys.filter((key) => /^janus[.:]/.test(key) && !stays.some((some) => some.test(key)) && !hrOnlyHere(key) && !keep(key));
  for (const key of gone) store.removeItem(key);
}

/** Before signing out: a short last try to send what is waiting. True when some of it is still here. */
export async function workLeft(timeoutMs = 4000) {
  await Promise.race([Promise.all([sendUnsaved(true), hrSaving(), flushBeforeLeaving(timeoutMs)]), new Promise((resolve) => setTimeout(resolve, timeoutMs))]);
  return hasWorkLeft();
}

/** Whether this browser holds work Janus has not taken. */
export async function hasWorkLeft() {
  return browserHasUnsaved() || (await queuedChanges()).length > 0;
}

/** Clears the browser once the session is over. `expired`: it ended by itself, so unsent work waits for its person. */
export async function leaveBrowser(expired = false) {
  closeStores();
  closeHr();
  setOfflineScope(null);
  try {
    if (expired) trimUnsaved();
    // Whose the work left is, and in which company, is needed to give it back.
    clearRecords((key) => expired && (isUnsavedKey(key) || key === OWNER_KEY || key === TENANT_KEY));
  } catch {
    /* private mode: nothing was kept */
  }
  await (expired ? endOffline() : wipeOffline()).catch(() => undefined);
}
