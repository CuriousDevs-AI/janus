"use client";

import * as React from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  getWorkspaceDefinition,
  isWorkspaceId,
  SWITCHABLE_WORKSPACES,
  type WorkspaceId,
} from "@/lib/workspace-config";
import { useSession } from "@/components/auth/session-provider";
import { homeForPermissions, homeWorkspace, mayOpenWorkspace, seesPortfolio } from "@/lib/access";
import { getNavSectionsForWorkspace, mayOpenBusinessPage, navItemFor } from "@/lib/nav-config";
import { scoped } from "@/lib/company/company";

interface WorkspaceContextValue {
  workspaceId: WorkspaceId;
  workspace: ReturnType<typeof getWorkspaceDefinition>;
  selectWorkspace: (workspaceId: WorkspaceId, href?: string) => void;
  /** A Business Management page this person may not open: the shell says why, in their own menus. */
  businessRefused: boolean;
  /** Another workspace this person may not open, named on the page that says so. */
  workspaceRefused: WorkspaceId | null;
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

/** The workspace of an address that names none: the path's own, or, when this person may not open
 * that one, a workspace of theirs whose menu has the page too (the AI Dashboard, Tickets). */
function ownWorkspaceFor(pathname: string, searchParams: { get(key: string): string | null }, permissions: string[]): WorkspaceId {
  const own = workspaceFromPath(pathname);
  const opens = (id: WorkspaceId) => id === "business" ? mayOpenBusinessPage(pathname, searchParams, permissions) : mayOpenWorkspace(id, permissions);
  if (own === "portfolio" || pathname.startsWith("/workspace/") || opens(own)) return own;
  const home = homeWorkspace(permissions);
  const theirs = [...(isWorkspaceId(home) ? [home] : []), ...SWITCHABLE_WORKSPACES, "business" as const];
  return theirs.find((id) => id !== "portfolio" && opens(id) && navItemFor(getNavSectionsForWorkspace(id), pathname, searchParams)) ?? own;
}

export function WorkspaceProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const router = useRouter();
  const session = useSession();
  const queryWorkspace = searchParams.get("workspace");
  const asked = isWorkspaceId(queryWorkspace)
    ? queryWorkspace
    : ownWorkspaceFor(pathname, searchParams, session.permissions);
  // Someone the Portfolio is not shared with keeps their own workspace's menus on its page (which
  // refuses them), never the Owner's Portfolio menu; so does someone on a Business Management page
  // their role does not open (the shell says why, instead of sending them away unexplained).
  const home = homeWorkspace(session.permissions);
  const businessRefused = asked === "business" && !mayOpenBusinessPage(pathname, searchParams, session.permissions);
  // "/" only picks the start page, and everyone has their own account page.
  const personal = pathname === "/" || pathname === "/account" || pathname.startsWith("/account/");
  const workspaceRefused = !personal && asked !== "portfolio" && asked !== "business" && !mayOpenWorkspace(asked, session.permissions) ? asked : null;
  const refused = (asked === "portfolio" && !seesPortfolio(session.tenants)) || businessRefused || workspaceRefused !== null;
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
    () => ({ workspaceId, workspace: getWorkspaceDefinition(workspaceId), selectWorkspace, businessRefused, workspaceRefused }),
    [selectWorkspace, workspaceId, businessRefused, workspaceRefused],
  );

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}

export function useWorkspace() {
  const value = React.useContext(WorkspaceContext);
  if (!value) throw new Error("WorkspaceProvider is missing");
  return value;
}
