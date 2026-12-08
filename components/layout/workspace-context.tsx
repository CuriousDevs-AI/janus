"use client";

import * as React from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  getWorkspaceDefinition,
  isWorkspaceId,
  type WorkspaceId,
} from "@/lib/workspace-config";
import { useSession } from "@/components/auth/session-provider";
import { homeWorkspace, managesBusiness, seesPortfolio } from "@/lib/access";

interface WorkspaceContextValue {
  workspaceId: WorkspaceId;
  workspace: ReturnType<typeof getWorkspaceDefinition>;
  selectWorkspace: (workspaceId: WorkspaceId, href?: string) => void;
}

const WorkspaceContext = React.createContext<WorkspaceContextValue | null>(null);

function workspaceFromPath(pathname: string): WorkspaceId {
  const moduleMatch = pathname.match(/^\/workspace\/([^/]+)/);
  if (moduleMatch && isWorkspaceId(moduleMatch[1])) return moduleMatch[1];
  if (pathname === "/portfolio" || pathname.startsWith("/portfolio/")) return "portfolio";
  if (pathname === "/team" || pathname.startsWith("/team/")) return "team-chat";
  // Business Management's own pages, so a direct link (/business/security, /business/billing) opens
  // with its menu, not CRM's with nothing lit. A ?workspace= on the link still wins.
  const business = ["/business", "/setup", "/plugins", "/settings", "/approvals", "/audit", "/activity", "/ai", "/agents", "/memory", "/evaluations"];
  if (business.some((prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`))) return "business";
  // Everything else (the product catalogue /products included, which lives in Quote Settings) is CRM & Sales.
  return "crm-sales";
}

export function WorkspaceProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const router = useRouter();
  const session = useSession();
  const queryWorkspace = searchParams.get("workspace");
  const asked = isWorkspaceId(queryWorkspace)
    ? queryWorkspace
    : workspaceFromPath(pathname);
  // Someone the Portfolio is not shared with keeps their own workspace's menus on its page (which
  // refuses them), never the Owner's Portfolio menu; so does someone on /business who does not
  // manage the business (that page says why, instead of sending them away unexplained).
  const home = homeWorkspace(session.permissions);
  const refused = (asked === "portfolio" && !seesPortfolio(session.tenants)) || (pathname === "/business" && !managesBusiness(session.permissions));
  const workspaceId: WorkspaceId = refused && isWorkspaceId(home) ? home : asked;

  const selectWorkspace = React.useCallback(
    (nextWorkspaceId: WorkspaceId, href?: string) => {
      const target = href ?? (nextWorkspaceId === "portfolio" ? "/portfolio" : nextWorkspaceId === "business" ? "/settings?tab=workspace&view=overview" : nextWorkspaceId === "crm-sales" ? "/dashboard" : nextWorkspaceId === "team-chat" ? "/team" : `/workspace/${nextWorkspaceId}`);
      const params = new URLSearchParams(target.split("?")[1] ?? "");
      params.set("workspace", nextWorkspaceId);
      const path = target.split("?")[0];
      router.push(`${path}?${params.toString()}`);
    },
    [router],
  );

  const value = React.useMemo(
    () => ({ workspaceId, workspace: getWorkspaceDefinition(workspaceId), selectWorkspace }),
    [selectWorkspace, workspaceId],
  );

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}

export function useWorkspace() {
  const value = React.useContext(WorkspaceContext);
  if (!value) throw new Error("WorkspaceProvider is missing");
  return value;
}
