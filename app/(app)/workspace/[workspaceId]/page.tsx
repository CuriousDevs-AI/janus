"use client";

import * as React from "react";
import { use } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ArrowRight, LockKeyhole, SearchX } from "lucide-react";
import { PageHeader } from "@/components/shared/page-header";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { getNavSectionsForWorkspace } from "@/lib/nav-config";
import { workspaceOff } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { UpgradeAction } from "@/components/shared/plan-lock";
import { OPERATIONAL_WORKSPACES, getWorkspaceDefinition, isWorkspaceId } from "@/lib/workspace-config";
import { useWorkspace } from "@/components/layout/workspace-context";
import { useSession } from "@/components/auth/session-provider";
import { HrPeopleWorkspace } from "@/components/hr-people/workspace";
import { FinanceWorkspace } from "@/components/finance/finance-workspace";
import { OperationsWorkspace } from "@/components/operations/operations-workspace";
import { ProjectsWorkspace } from "@/components/projects/projects-workspace";
import { SupportWorkspace } from "@/components/support/support-workspace";
import { ITWorkspace } from "@/components/it/it-workspace";
import { homeForPermissions, mayOpenWorkspace } from "@/lib/access";
import { EmptyState } from "@/components/shared/empty-state";
import { Button } from "@/components/ui/button";
import { businessHome } from "@/lib/company/company";

// Workspaces with their own addresses, not /workspace/<id>.
const ELSEWHERE: Record<string, { name: string; href: string }> = {
  business: { name: "Business Management", href: businessHome },
  "crm-sales": { name: "CRM & Sales", href: "/dashboard?workspace=crm-sales" },
};


export default function WorkspacePage({
  params,
}: {
  params: Promise<{ workspaceId: string }>;
}) {
  return (
    <React.Suspense fallback={<div className="min-h-full bg-background" />}>
      <WorkspacePageInner params={params} />
    </React.Suspense>
  );
}

function WorkspacePageInner({
  params,
}: {
  params: Promise<{ workspaceId: string }>;
}) {
  const { workspaceId: routeWorkspaceId } = use(params);
  const { workspace } = useWorkspace();
  const session = useSession();
  const searchParams = useSearchParams();
  const switchedOn = useApi<Array<{ type: string; status: string }>>("/workspaces");
  const plan = session.locked?.[routeWorkspaceId.replaceAll("-", "_")];
  // Switched off while this page is open: seen on coming back to it, or as soon as the server
  // refuses something here, so its records do not stay on the screen.
  const recheck = switchedOn.reload;
  React.useEffect(() => {
    window.addEventListener("focus", recheck);
    window.addEventListener(workspaceOff, recheck);
    return () => { window.removeEventListener("focus", recheck); window.removeEventListener(workspaceOff, recheck); };
  }, [recheck]);

  if (!isWorkspaceId(routeWorkspaceId) || routeWorkspaceId in ELSEWHERE) {
    const elsewhere = isWorkspaceId(routeWorkspaceId) && mayOpenWorkspace(routeWorkspaceId, session.permissions) ? ELSEWHERE[routeWorkspaceId] : undefined;
    return <div className="mx-auto max-w-[800px] px-6 py-10">
      <EmptyState
        icon={SearchX}
        title={elsewhere ? `${elsewhere.name} has its own address` : "There is no such workspace"}
        description={elsewhere ? "The link you followed points to an old address." : `Janus has no workspace called “${routeWorkspaceId}”. The link may be mistyped or out of date.`}
        action={<Button asChild size="sm"><Link href={elsewhere?.href ?? homeForPermissions(session.permissions)}>{elsewhere ? `Open ${elsewhere.name}` : `Back to ${session.tenant.name}`}</Link></Button>}
      />
    </div>;
  }

  if (!mayOpenWorkspace(routeWorkspaceId, session.permissions)) {
    return <p className="p-6 text-sm text-muted-foreground">You do not have permission to open this workspace.</p>;
  }

  // A switched-off workspace is hidden, not deleted: its records stay and come back when it is switched on.
  // The server refuses a switched-off workspace's routes too (business/access.py).
  if (OPERATIONAL_WORKSPACES.includes(routeWorkspaceId) && switchedOn.data && !switchedOn.data.some((item) => item.status === "active" && item.type === routeWorkspaceId.replaceAll("-", "_"))) {
    return (
      <div className="mx-auto flex max-w-[1200px] flex-col">
        <PageHeader title={`${workspace.name} is not switched on`} description="This workspace is off for the current company." />
        <div className="px-6 pb-10"><Card><CardContent className="flex flex-col items-start gap-3 p-6 text-sm text-muted-foreground">
          {plan ? <><p>It is in the {plan} plan. Anything already recorded in it is kept.</p><UpgradeAction plan={plan} /></>
            : <p>Its records are kept. The Owner or an admin can switch it on in Business Management → Workspaces.</p>}
        </CardContent></Card></div>
      </div>
    );
  }

  if (routeWorkspaceId === "hr-people") {
    return <HrPeopleWorkspace />;
  }

  if (routeWorkspaceId === "finance-accounting") {
    return <FinanceWorkspace />;
  }

  if (routeWorkspaceId === "operations-inventory") {
    return <OperationsWorkspace />;
  }

  if (routeWorkspaceId === "projects-delivery") {
    return <ProjectsWorkspace />;
  }

  if (routeWorkspaceId === "customer-support") {
    return <SupportWorkspace />;
  }

  if (routeWorkspaceId === "it-infrastructure") {
    return <ITWorkspace />;
  }

  const selectedWorkspace = getWorkspaceDefinition(routeWorkspaceId);
  const sections = getNavSectionsForWorkspace(routeWorkspaceId);
  const features = sections.flatMap((section) => section.items).filter((item) => !item.href.includes("/settings"));
  const view = searchParams.get("view");
  const activeFeature = features.find((feature) => {
    const featureView = new URLSearchParams(feature.href.split("?")[1] ?? "").get("view");
    return view ? featureView === view : feature.href.split("?")[0] === `/workspace/${routeWorkspaceId}`;
  });
  const activeTitle = activeFeature?.label ?? `${selectedWorkspace.name} Overview`;

  return (
    <div className="mx-auto flex max-w-[1200px] flex-col">
      <PageHeader
        title={activeTitle}
        description={`${selectedWorkspace.description} This workspace stays scoped to its own records, actions and permissions.`}
        actions={<Badge variant="neutral">Workspace preview</Badge>}
      />
      <div className="grid gap-4 px-6 pb-10 lg:grid-cols-[1.4fr_1fr]">
        <Card>
          <CardHeader>
            <CardTitle>{activeTitle}</CardTitle>
            <CardDescription>
              {selectedWorkspace.status === "planned" ? "This area is not available yet." : `This view is ready for connected ${selectedWorkspace.name} records and management actions.`}
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {selectedWorkspace.status === "planned" ? (
              <div className="flex flex-col gap-3 rounded-md border border-dashed border-border bg-surface-2 p-4">
                <Badge variant="neutral" className="w-fit">Coming soon</Badge>
                <p className="text-sm text-muted-foreground">
                  {selectedWorkspace.name} is being built. Its screens will appear here once they are ready. Nothing is shown as live until then.
                </p>
                <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Planned areas</p>
                <ul className="grid gap-1 text-sm text-muted-foreground sm:grid-cols-2">
                  {features.map((feature) => (
                    <li key={feature.label} className="flex items-center gap-2">
                      <span className="size-1.5 rounded-full bg-border" aria-hidden />
                      {feature.label}
                    </li>
                  ))}
                </ul>
              </div>
            ) : (
              <>
                <div className="grid gap-3 sm:grid-cols-3">
                  {["Records", "Actions", "Reports"].map((label) => (
                    <div key={label} className="rounded-md border border-border bg-surface-2 p-3">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{label}</span>
                        <Badge variant="neutral">Awaiting data</Badge>
                      </div>
                      <p className="mt-2 text-xs text-muted-foreground">Connect this workspace to enable {label.toLowerCase()}.</p>
                    </div>
                  ))}
                </div>
                <div className="grid gap-2 sm:grid-cols-2">
                  {features.map((feature) => {
                    const Icon = feature.icon;
                    return (
                      <Link
                        key={feature.label}
                        href={feature.href}
                        className="group flex items-center gap-3 rounded-md border border-border px-3 py-3 transition-colors hover:border-accent-border hover:bg-accent-muted"
                      >
                        <span className="flex size-8 shrink-0 items-center justify-center rounded-md bg-surface-2 text-muted-foreground group-hover:text-accent">
                          <Icon className="size-4" />
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block text-sm font-medium">{feature.label}</span>
                          <span className="block text-xs text-muted-foreground">Open workspace view</span>
                        </span>
                        <ArrowRight className="size-3.5 text-muted-foreground group-hover:text-accent" />
                      </Link>
                    );
                  })}
                </div>
              </>
            )}
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Access context</CardTitle>
            <CardDescription>Workspace access follows the active business membership.</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-3 text-sm">
            <div className="flex items-start gap-3 rounded-md bg-surface-2 p-3">
              <LockKeyhole className="mt-0.5 size-4 shrink-0 text-accent" />
              <p className="text-muted-foreground">
                You are viewing this module from <span className="font-medium text-foreground">{workspace.name}</span>.
                Permission-aware data loading will use the current business membership when this module is connected.
              </p>
            </div>
            <Link href="/settings?tab=team&workspace=business" className="text-sm text-accent hover:underline">
              Manage members and roles →
            </Link>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
