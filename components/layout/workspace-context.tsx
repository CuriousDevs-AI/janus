"use client";

import * as React from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  getWorkspaceDefinition,
  isWorkspaceId,
  type WorkspaceId,
} from "@/lib/workspace-config";
import { useSession } from "@/components/auth/session-provider";
import { homeForPermissions, homeWorkspace, mayOpenWorkspace, seesPortfolio } from "@/lib/access";
import { mayOpenBusinessPage } from "@/lib/nav-config";
import { scoped } from "@/lib/company/company";

interface WorkspaceContextValue {
  workspaceId: WorkspaceId;
  workspace: ReturnType<typeof getWorkspaceDefinition>;
  selectWorkspace: (workspaceId: WorkspaceId, href?: string) => void;
  /** A Business Management page this person may not open: the shell says why, in their own menus. */
  businessRefused: boolean;
}

const WorkspaceContext = React.createContext<WorkspaceContextValue | null>(null);
// The workspace this person last worked in, per company and browser: "/" opens it again.
const LAST_WORKSPACE = "janus.lastWorkspace";

/** A workspace's first page. */
export function workspaceStart(workspaceId: WorkspaceId) {
  const target = workspaceId === "portfolio" ? "/portfolio" : workspaceId === "business" ? "/settings?tab=workspace&view=overview" : workspaceId === "crm-sales" ? "/dashboard" : workspaceId === "team-chat" ? "/team" : `/workspace/${workspaceId}`;
  const params = new URLSearchParams(target.split("?")[1] ?? "");
  params.set("workspace", workspaceId);
  return `${target.split("?")[0]}?${params.toString()}`;
}

/** Where "/" sends someone: the workspace they last worked in if they may still open it, else the
 * start page of their role. */
export function startPage(permissions: string[], tenants: Parameters<typeof seesPortfolio>[0]) {
  let last: string | null = null;
  try { last = window.localStorage.getItem(scoped(LAST_WORKSPACE)); } catch { /* storage blocked: the role's start page */ }
  const open = isWorkspaceId(last) && (last === "portfolio" ? seesPortfolio(tenants) : mayOpenWorkspace(last, permissions));
  return open ? workspaceStart(last as WorkspaceId) : homeForPermissions(permissions);
}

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
  // refuses them), never the Owner's Portfolio menu; so does someone on a Business Management page
  // their role does not open (the shell says why, instead of sending them away unexplained).
  const home = homeWorkspace(session.permissions);
  const businessRefused = asked === "business" && !mayOpenBusinessPage(pathname, searchParams, session.permissions);
  const refused = (asked === "portfolio" && !seesPortfolio(session.tenants)) || businessRefused;
  const workspaceId: WorkspaceId = refused && isWorkspaceId(home) ? home : asked;

  const selectWorkspace = React.useCallback(
    (nextWorkspaceId: WorkspaceId, href?: string) => {
      if (!href) return router.push(workspaceStart(nextWorkspaceId));
      const params = new URLSearchParams(href.split("?")[1] ?? "");
      params.set("workspace", nextWorkspaceId);
      router.push(`${href.split("?")[0]}?${params.toString()}`);
    },
    [router],
  );
  // "/" only passes through on its way to a start page; any other page is where the person works.
  React.useEffect(() => {
    if (pathname === "/" || refused) return;
    try { window.localStorage.setItem(scoped(LAST_WORKSPACE), workspaceId); } catch { /* storage blocked: "/" uses the role's start page */ }
  }, [pathname, refused, workspaceId]);

  const value = React.useMemo(
    () => ({ workspaceId, workspace: getWorkspaceDefinition(workspaceId), selectWorkspace, businessRefused }),
    [selectWorkspace, workspaceId, businessRefused],
  );

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}

export function useWorkspace() {
  const value = React.useContext(WorkspaceContext);
  if (!value) throw new Error("WorkspaceProvider is missing");
  return value;
}
