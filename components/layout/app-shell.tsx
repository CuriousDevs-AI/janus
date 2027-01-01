"use client";

import * as React from "react";
import { useSession } from "@/components/auth/session-provider";
import { api, message } from "@/lib/api/client";
import { isSetupDone, opensDuringSetup } from "@/lib/company/setup-steps";
import { Button } from "@/components/ui/button";
import { toast } from "sonner";
import { Sidebar } from "@/components/layout/sidebar";
import { Topbar } from "@/components/layout/topbar";
import { CommandPalette } from "@/components/layout/command-palette";
import { MobileSidebar } from "@/components/layout/mobile-sidebar";
import { usePathname, useRouter } from "next/navigation";
import { WorkspaceProvider, useWorkspace } from "@/components/layout/workspace-context";
import { VoiceCallProvider, useVoiceCall } from "@/components/team/voice-call";
import { AnnouncementWatcher } from "@/components/team/team-posts";
import { useAutoAway, useCallStatus, useStatusExpiry } from "@/lib/hooks/use-auto-status";
import { useProfileStore } from "@/lib/stores/profile-store";
import { loadAndApplyAppearance } from "@/lib/appearance";
import { PwaRuntime } from "@/components/pwa/pwa-runtime";
import { PendingCallUploads } from "@/components/calls/call-recorder";
import { BusinessRefused, WorkspaceRefused } from "@/components/business/business-refused";
import { getWorkspaceDefinition } from "@/lib/workspace-config";

export function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <React.Suspense fallback={<div className="min-h-dvh bg-background" />}>
      <WorkspaceProvider>
        <VoiceCallProvider>
          <AppShellContent>{children}</AppShellContent>
        </VoiceCallProvider>
      </WorkspaceProvider>
    </React.Suspense>
  );
}

function AppShellContent({ children }: { children: React.ReactNode }) {
  const session = useSession();
  const [sending, setSending] = React.useState(false);
  const pathname = usePathname();
  const router = useRouter();
  const { workspaceId, businessRefused, workspaceRefused } = useWorkspace();
  React.useEffect(() => { loadAndApplyAppearance(workspaceId); }, [workspaceId]);
  // A workspace or a Business Management page the role cannot open says why, in the person's own
  // menus (workspace-context), rather than sending them away unexplained.
  // An Owner whose account has not chosen a plan chooses one first, then goes on where they were.
  const [needsPlan, setNeedsPlan] = React.useState(false);
  const [setupDone, setSetupDone] = React.useState<boolean | null>(null);
  React.useEffect(() => {
    if (session.role !== "owner") return;
    let live = true;
    Promise.all([
      api<{ owner: boolean; chosen: boolean }>("/billing"),
      api<{ setupCompleted: boolean; completedSteps?: string[] }>("/business/setup"),
    ])
      .then(([billing, setup]) => {
        if (!live) return;
        if (billing.owner && !billing.chosen) setNeedsPlan(true);
        setSetupDone(isSetupDone(setup));
      })
      .catch(() => {});
    return () => { live = false; };
  }, [session.role]);
  React.useEffect(() => {
    const refresh = () => {
      api<{ setupCompleted: boolean; completedSteps?: string[] }>("/business/setup")
        .then((setup) => setSetupDone(isSetupDone(setup)))
        .catch(() => {});
    };
    window.addEventListener("janus:setup-changed", refresh);
    return () => window.removeEventListener("janus:setup-changed", refresh);
  }, []);
  React.useEffect(() => {
    if (needsPlan && pathname !== "/choose-plan") router.replace(`/choose-plan?next=${encodeURIComponent(pathname)}`);
  }, [needsPlan, pathname, router]);
  // Until setup is done, every other page sends the Owner back to it.
  React.useEffect(() => {
    if (setupDone === false && !opensDuringSetup(pathname + window.location.search)) router.replace("/portfolio?view=companies");
  }, [setupDone, pathname, router]);
  // Choosing a plan fills the screen, before any workspace.
  if (pathname === "/choose-plan") return <main className="h-dvh overflow-y-auto">{children}</main>;
  return (
    <div className="flex h-dvh w-full overflow-hidden bg-background">
      {/* The first stop for a keyboard: past the menu, to the page. */}
      <a href="#page" className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[60] focus:border focus:border-border-strong focus:bg-surface focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:shadow-lg">Skip to content</a>
      <Sidebar />
      <MobileSidebar />
      <div className="flex min-w-0 flex-1 flex-col">
        <Topbar />
        {/* relative: hidden controls inside (a file picker's sr-only input) stay in the scrolling
            area instead of stretching the whole page below the screen. */}
        <main id="page" tabIndex={-1} className="app-main relative flex-1 overflow-y-scroll outline-none">
          {session.tenant.sandbox && (
            <div role="status" className="sticky top-0 z-20 flex flex-wrap items-center justify-between gap-2 border-b border-warning/40 bg-warning px-4 py-2 text-sm font-medium text-black sm:px-6">
              <span>Sandbox: a copy for trying things out. Nothing is sent to customers from here: emails, WhatsApp messages and webhooks stop.</span>
            </div>
          )}
          {!session.user.email_verified_at && (
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-warning/30 bg-warning-muted px-6 py-3 text-sm">
              <p>Verify your email to connect lead sources.</p>
              <div className="flex gap-2">
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={sending}
                  onClick={async () => {
                    setSending(true);
                    try {
                      const result = await api<{ message: string }>(
                        "/auth/resend-verification",
                        {
                          method: "POST",
                          body: JSON.stringify({ email: session.user.email }),
                        },
                      );
                      toast.success(result.message);
                    } catch (error) {
                      toast.error(message(error));
                    } finally {
                      setSending(false);
                    }
                  }}
                >
                  Resend email
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => window.location.reload()}
                >
                  I&apos;ve verified
                </Button>
              </div>
            </div>
          )}
          {businessRefused ? <BusinessRefused /> : workspaceRefused ? <WorkspaceRefused name={getWorkspaceDefinition(workspaceRefused).name} /> : <div key={pathname} style={{ animation: "var(--animate-slide-in)" }}>{children}</div>}
        </main>
      </div>
      <CommandPalette />
      <AnnouncementWatcher />
      <StatusAutoManager />
      <PwaRuntime />
      <PendingCallUploads />
    </div>
  );
}

function StatusAutoManager() {
  useAutoAway();
  const call = useVoiceCall();
  useCallStatus(Boolean(call.spaceId), call.spaceName);
  const clearAt = useProfileStore((s) => s.statusClearAt);
  const clearCustomStatus = useProfileStore((s) => s.clearCustomStatus);
  useStatusExpiry(clearAt, clearCustomStatus);
  return null;
}
