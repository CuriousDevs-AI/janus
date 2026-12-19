"use client";

import * as React from "react";
import { useSession } from "@/components/auth/session-provider";
import { useWorkspace } from "@/components/layout/workspace-context";
import { InstallBanner } from "@/components/pwa/install-janus";
import { businessHome } from "@/lib/company/company";
import { keepsOfflineLists, scopeKey } from "@/lib/offline/core";
import { HOME_POINTER, readPointer, wipeOffline, writePointer } from "@/lib/offline/store";
import { refreshOfflineLists, setOfflineScope, syncChanges } from "@/lib/offline/sync";
import type { WorkspaceId } from "@/lib/workspace-config";

/** Each workspace's home, as the workspace switcher opens it (components/layout/workspace-context.tsx). */
function homeOf(id: WorkspaceId) {
  if (id === "portfolio") return "/portfolio";
  if (id === "business") return businessHome;
  if (id === "crm-sales") return "/dashboard?workspace=crm-sales";
  if (id === "team-chat") return "/team";
  return `/workspace/${id}?workspace=${id}`;
}

/**
 * The installable app's background work inside the signed-in app: registers the service worker,
 * keeps this person's offline copy (per company and person; a different one than last time is
 * wiped first), sends offline changes when Janus can be reached, and remembers the workspace home
 * the installed app opens at. Shows the phone install banner.
 */
export function PwaRuntime() {
  const session = useSession();
  const { workspaceId } = useWorkspace();
  const scope = scopeKey(session.tenant.id, session.user.id);
  const userName = session.user.name;
  const companyName = session.tenant.name;
  const timeZone = session.tenant.timezone || "Asia/Kolkata";
  const canWrite = session.permissions.includes("leads:write");
  const keepsLists = keepsOfflineLists(session.permissions);

  React.useEffect(() => {
    if (!scope) return;
    let live = true;
    const cleanups: Array<() => void> = [];
    const who = { userName, companyName, timeZone, canWrite };
    const refresh = (force = false) => { if (navigator.onLine && keepsLists) void refreshOfflineLists(scope, who, force).catch(() => undefined); };
    const sync = (now = false) => { if (navigator.onLine) void syncChanges(scope, { now }); };
    void (async () => {
      // Another person or company used this browser last: their copy goes before anything is kept.
      if (readPointer() !== scope) await wipeOffline().catch(() => undefined);
      if (!live) return;
      writePointer(scope);
      setOfflineScope(scope);
      await registerWorker();
      if (!live) return;
      sync();
      refresh();
      const onOnline = () => { sync(true); refresh(); };
      const onVisible = () => { if (document.visibilityState === "visible") { sync(true); refresh(); } };
      const onMessage = (event: MessageEvent) => { if (event.data?.type === "janus-sync") sync(true); };
      window.addEventListener("online", onOnline);
      document.addEventListener("visibilitychange", onVisible);
      navigator.serviceWorker?.addEventListener("message", onMessage);
      const timer = window.setInterval(() => { sync(); refresh(); }, 5 * 60_000);
      cleanups.push(() => {
        window.removeEventListener("online", onOnline);
        document.removeEventListener("visibilitychange", onVisible);
        navigator.serviceWorker?.removeEventListener("message", onMessage);
        window.clearInterval(timer);
      });
    })();
    return () => { live = false; cleanups.forEach((cleanup) => cleanup()); };
  }, [scope, userName, companyName, timeZone, canWrite, keepsLists]);

  React.useEffect(() => {
    try { window.localStorage.setItem(HOME_POINTER, homeOf(workspaceId)); } catch { /* private mode */ }
  }, [workspaceId]);

  return <InstallBanner />;
}

/** The same worker push uses (lib/pwa/push.ts registers it the same way); then the offline pages are stored. */
async function registerWorker() {
  if (!("serviceWorker" in navigator)) return;
  try {
    await navigator.serviceWorker.register("/sw.js", { scope: "/", updateViaCache: "none" });
    const registration = await navigator.serviceWorker.ready;
    registration.active?.postMessage({ type: "janus-warm" });
  } catch {
    /* no service worker (private mode, an old browser): Janus works online as before */
  }
}
