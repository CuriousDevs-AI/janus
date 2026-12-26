"use client";

import { api } from "@/lib/api/client";
import { claimStores, editsPerson, hasUnsavedStores, isUnsavedKey, OWNER_KEY, TENANT_KEY } from "@/lib/stores/workspace-storage";
import { wipeOffline } from "@/lib/offline/store";
import { flushBeforeLeaving, setOfflineScope } from "@/lib/offline/sync";
import { clearRecords } from "@/lib/auth/leave-browser";
import { closeHr, openHr } from "@/lib/stores/hr-browser";

/**
 * Moving a real account between its companies. The server issues a new session for the other company
 * (/me/switch-tenant), and the browser forgets what it kept for the old one before the page reloads.
 * The preview's companies live in lib/company/company.ts instead.
 */

/** Whose session it is, as the stores write it: the company, then the person. */
export const ownerOf = (me: { tenant: { id: string }; user: { id: string } }) => `${me.tenant.id}:${me.user.id}`;

/** Records whose session this browser is in, and in which company. Different from last time means it
 * moved elsewhere (another tab, a new sign-in), so the copies kept for the old one are dropped
 * before any store loads. With none recorded, whose copies they are is unknown, so they go too.
 * `only`: it is the one company this person has. Returns true when the page must reload, as it opened with what was kept for the old one. */
export function rememberSession(tenant: string, owner: string, only: boolean): boolean {
  const moved = claimBrowser(tenant, owner);
  if (moved) closeHr();
  return moved || openHr(owner, only);
}

function claimBrowser(tenant: string, owner: string): boolean {
  try {
    const before = window.localStorage.getItem(OWNER_KEY);
    const sameCompany = window.localStorage.getItem(TENANT_KEY) === tenant;
    claimStores(owner, sameCompany);
    window.localStorage.setItem(TENANT_KEY, tenant);
    if (before ? before === owner : sameCompany) return false;
    const person = owner.split(":")[1];
    const samePerson = before?.split(":")[1] === person;
    clearRecords((key) => key === OWNER_KEY || key === TENANT_KEY || editsPerson(key) === person || (samePerson && isUnsavedKey(key)));
    return before !== null;
  } catch {
    /* private mode: nothing is kept between loads, so there is nothing to drop */
    return false;
  }
}

/** Another tab moved the session (the cookie is shared) to another company or person, or signed out, so this tab reloads into that. */
export function watchSession(tenant: string, owner: string) {
  const listener = (event: StorageEvent) => {
    const current = event.key === TENANT_KEY ? tenant : event.key === OWNER_KEY ? owner : null;
    const signedOut = event.key === OWNER_KEY && event.newValue === null;
    if (signedOut || (current && event.newValue && event.newValue !== current)) window.location.reload();
  };
  window.addEventListener("storage", listener);
  return () => window.removeEventListener("storage", listener);
}

export class UnsavedChangesError extends Error {
  constructor() {
    super("Some changes here are still being saved. Try again in a moment.");
  }
}

/** Opens another company. Refused while this one still has edits waiting to be saved. */
export async function switchTenant(id: string, to: string, name?: string) {
  if (hasUnsavedStores()) throw new UnsavedChangesError();
  // The page reloads into the other company; say so over it instead of leaving a blank screen.
  const cover = showOpening(name);
  // Offline changes made in this company get a short try to send while the session is still here.
  await flushBeforeLeaving();
  try {
    await api("/me/switch-tenant", { method: "POST", body: JSON.stringify({ tenant_id: Number(id) }) });
  } catch (error) {
    cover.remove();
    throw error;
  }
  // This company's offline copy and the app caches go; the next company's fills on arrival.
  setOfflineScope(null);
  await wipeOffline().catch(() => undefined);
  try {
    // The browser is this person's in the other company from here on, so the next page finds it ready.
    const person = window.localStorage.getItem(OWNER_KEY)?.split(":")[1];
    closeHr();
    clearRecords(isUnsavedKey);
    if (person) window.localStorage.setItem(OWNER_KEY, `${id}:${person}`);
    window.localStorage.setItem(TENANT_KEY, id);
  } catch {
    /* private mode */
  }
  window.location.assign(to);
}

/** A cover saying which company is opening, left in place until the next page replaces it. */
function showOpening(name?: string) {
  const cover = document.createElement("div");
  cover.setAttribute("role", "status");
  cover.style.cssText = "position:fixed;inset:0;z-index:100;display:flex;align-items:center;justify-content:center;background:color-mix(in srgb, var(--background) 82%, transparent);backdrop-filter:blur(2px);font-size:14px;color:var(--foreground)";
  cover.textContent = name ? `Opening ${name}…` : "Opening the company…";
  document.body.appendChild(cover);
  return cover;
}
