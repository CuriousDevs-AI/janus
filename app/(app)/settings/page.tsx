"use client";

import * as React from "react";
import { useRouter, useSearchParams } from "next/navigation";
import {
  Building2,
  Users,
  Database,
  Bell,
  Lock,
  CreditCard,
  Loader2,
  ScrollText,
  type LucideIcon,
} from "lucide-react";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { PageHeader } from "@/components/shared/page-header";
import { cn } from "@/lib/utils";
const WorkspaceSection = React.lazy(() => import("@/components/settings/workspace-section").then((m) => ({ default: m.WorkspaceSection })));
const AISection = React.lazy(() => import("@/components/settings/ai-section").then((m) => ({ default: m.AISection })));
import { useWorkspace } from "@/components/layout/workspace-context";
import { LivePeopleAccess } from "@/components/business/people-access-live";

type SettingsTab = "workspace" | "team" | "ai";

/**
 * Company settings. Each thing has one home: people and roles are People & Access, the audit trail
 * is Audit Logs, the plan is Plan & billing, knowledge is Knowledge, and your own notifications and
 * security are in My account. The old tabs for those still open, by sending you to that home.
 */
const TABS: { value: SettingsTab | string; label: string; icon: LucideIcon | React.ComponentType<{ className?: string }>; href?: (workspace: string) => string }[] = [
  { value: "workspace", label: "Workspace", icon: Building2 },
  { value: "team", label: "People & Access", icon: Users },
  { value: "ai", label: "AI", icon: CuriousdevsLogo },
  { value: "knowledge", label: "Knowledge", icon: Database, href: (workspace) => `/knowledge?workspace=${workspace}` },
  { value: "notifications", label: "Notifications", icon: Bell, href: (workspace) => `/account?tab=notifications&workspace=${workspace}` },
  { value: "security", label: "Security", icon: Lock, href: (workspace) => `/account?tab=security&workspace=${workspace}` },
  { value: "billing", label: "Plan & billing", icon: CreditCard, href: () => "/business/billing?workspace=business" },
  { value: "audit", label: "Audit Logs", icon: ScrollText, href: () => "/audit?workspace=business" },
];
/** Tabs that were once here: roles live in People & Access; automation settings were removed. */
const MOVED: Record<string, string> = { roles: "team", automation: "workspace" };

export default function SettingsPage() {
  return (
    <React.Suspense fallback={<div className="flex h-64 items-center justify-center"><Loader2 className="size-5 animate-spin text-muted-foreground" /></div>}>
      <SettingsPageInner />
    </React.Suspense>
  );
}

function SettingsPageInner() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { workspaceId } = useWorkspace();
  const businessMode = workspaceId === "business";
  const requested = searchParams.get("tab") ?? "workspace";
  const tabParam = MOVED[requested] ?? requested;
  const moved = TABS.find((tab) => tab.value === tabParam && tab.href);
  const activeTab: SettingsTab = (["workspace", "team", "ai"] as string[]).includes(tabParam) ? tabParam as SettingsTab : "workspace";
  const view = searchParams.get("view");

  // Bare /settings in Business has no menu item of its own: open the Business Overview.
  const bare = businessMode && activeTab === "workspace" && !view;
  React.useEffect(() => {
    if (moved?.href) router.replace(moved.href(workspaceId));
    else if (bare) router.replace("/settings?tab=workspace&view=overview&workspace=business");
  }, [moved, router, workspaceId, bare]);

  const ownHeader = activeTab === "team" || (activeTab === "workspace" && (view === "overview" || view === "workspaces"));
  const pageHeader = activeTab === "ai"
      ? { title: "AI", description: "The company's own AI key, used by every AI feature." }
      : view === "settings"
        ? { title: "Business Settings", description: "How the company is organised, what everyone is notified about, and a copy of all its records." }
        : view === "profile"
          ? { title: "Company Profile", description: "Who the company is: its name, legal details, addresses and locations." }
        : { title: "Settings", description: "The company's configuration." };

  function setTab(tab: (typeof TABS)[number]) {
    if (tab.href) { router.push(tab.href(workspaceId)); return; }
    // Stay in the workspace the page was opened in.
    router.replace(`/settings?tab=${tab.value}${workspaceId !== "business" ? `&workspace=${workspaceId}` : ""}`);
  }

  if (moved || bare) return <div className="flex h-64 items-center justify-center"><Loader2 className="size-5 animate-spin text-muted-foreground" /></div>;

  return (
    <div className="mx-auto flex max-w-[1400px] flex-col">
      {!ownHeader && <PageHeader title={pageHeader.title} description={pageHeader.description} />}

      <div className={cn(
        "grid grid-cols-1 gap-6 px-6 pb-10",
        businessMode ? "" : "md:grid-cols-[200px_1fr]",
      )}>
        {/* In Business Management the menu on the left is the navigation; elsewhere these tabs are. */}
        <nav className={cn(
          "flex gap-1 overflow-x-auto md:flex-col md:overflow-visible",
          businessMode && "hidden",
        )}>
          {TABS.map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.value;
            return (
              <button
                key={tab.value}
                onClick={() => setTab(tab)}
                className={cn(
                  "flex shrink-0 items-center gap-2.5 rounded-md border border-transparent px-3 py-2 text-left text-[13px] transition-colors",
                  active
                    ? "border-accent-border bg-accent-muted text-foreground"
                    : "text-muted-foreground hover:bg-surface-2 hover:text-foreground"
                )}
              >
                <Icon className={cn("size-3.5 shrink-0", active && "text-accent")} />
                {tab.label}
              </button>
            );
          })}
        </nav>

        <div className="min-w-0">
          <React.Suspense fallback={<div className="animate-pulse rounded-lg bg-surface-2 h-40" />}>
            {activeTab === "workspace" && <WorkspaceSection key={`${searchParams.get("view") ?? "default"}-${searchParams.get("section") ?? ""}`} />}
            {activeTab === "team" && <LivePeopleAccess initialSection={requested === "roles" ? "roles" : undefined} />}
            {activeTab === "ai" && <AISection />}
          </React.Suspense>
        </div>
      </div>
    </div>
  );
}
