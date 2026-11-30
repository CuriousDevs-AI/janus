"use client";

import { useEffect } from "react";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { safeHome } from "@/lib/offline/core";
import { HOME_POINTER } from "@/lib/offline/store";

/**
 * Where the installed app opens (the manifest's start_url): on to the workspace home this person
 * used last on this device, or Leads. Signed out, that page sends them to sign in as usual.
 */
export default function LaunchPage() {
  useEffect(() => {
    let home: string | null = null;
    try { home = window.localStorage.getItem(HOME_POINTER); } catch { /* private mode */ }
    window.location.replace(safeHome(home));
  }, []);
  return (
    <div className="flex min-h-dvh flex-col items-center justify-center gap-4 text-sm">
      <CuriousdevsLogo className="size-16 text-accent" loading />
      <p role="status">Opening Janus…</p>
    </div>
  );
}
