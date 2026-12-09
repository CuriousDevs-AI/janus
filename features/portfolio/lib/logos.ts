"use client";

import * as React from "react";
import { api, apiFetch } from "@/lib/api/client";

/**
 * Portfolio company logos, stored on the server at /portfolio/companies/:id/logo. A copy in
 * localStorage shows the last known logo at once; each company's logo is asked of the server once
 * per page load, so a logo saved in another browser (or removed there) shows here too.
 */

const KEY = "janus.portfolio.logos";
const none: Record<string, string> = {};
const listeners = new Set<() => void>();
const asked = new Set<string>();
let logos: Record<string, string> | null = null;

function current(): Record<string, string> {
  if (typeof window === "undefined") return none;
  if (logos === null) {
    try {
      logos = JSON.parse(window.localStorage.getItem(KEY) ?? "{}") as Record<string, string>;
    } catch {
      logos = {};
    }
  }
  return logos;
}

function remember(companyId: string, dataUrl: string | undefined) {
  const next = { ...current() };
  if (dataUrl) next[companyId] = dataUrl;
  else delete next[companyId];
  logos = next;
  try {
    window.localStorage.setItem(KEY, JSON.stringify(next));
  } catch { /* private mode */ }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  const fromOtherTab = (event: StorageEvent) => {
    if (event.key !== KEY) return;
    logos = null;
    listener();
  };
  listeners.add(listener);
  window.addEventListener("storage", fromOtherTab);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", fromOtherTab);
  };
}

function asDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => resolve(reader.result as string);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

async function refresh(companyId: string) {
  if (asked.has(companyId)) return;
  asked.add(companyId);
  try {
    // An expired session is refreshed and the logo asked again.
    const response = await apiFetch(`/portfolio/companies/${companyId}/logo`);
    // 204: the company has no logo; 404: not a company this person sees in the Portfolio.
    if (response.status === 204 || response.status === 404) {
      if (current()[companyId]) remember(companyId, undefined);
      return;
    }
    // Any other refusal or failure is asked again when a logo next mounts, not in a loop.
    if (!response.ok) {
      asked.delete(companyId);
      return;
    }
    const dataUrl = await asDataUrl(await response.blob());
    if (current()[companyId] !== dataUrl) remember(companyId, dataUrl);
  } catch {
    asked.delete(companyId);
  }
}

export function readPortfolioLogo(companyId: string): string | undefined {
  return current()[companyId];
}

/** The logos of these companies, kept up to date with the server. */
export function usePortfolioLogos(companyIds: readonly string[]): Record<string, string> {
  const shown = React.useSyncExternalStore(subscribe, current, () => none);
  const wanted = companyIds.join(",");
  React.useEffect(() => {
    for (const id of wanted.split(",")) if (id) void refresh(id);
  }, [wanted]);
  return shown;
}

/** Saves or removes the logo on the server; the copy here changes only once the server has it. */
export async function savePortfolioLogo(companyId: string, dataUrl: string | undefined) {
  const path = `/portfolio/companies/${companyId}/logo`;
  if (dataUrl) {
    const body = new FormData();
    body.append("file", await (await fetch(dataUrl)).blob(), "logo");
    await api(path, { method: "PUT", body });
  } else {
    await api(path, { method: "DELETE" });
  }
  remember(companyId, dataUrl);
}
