"use client";

import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { ShieldAlert } from "lucide-react";
import { useSession } from "@/components/auth/session-provider";
import { EmptyState } from "@/components/shared/empty-state";
import { Button } from "@/components/ui/button";
import { homeForPermissions, roleLabel, seesBusiness } from "@/lib/access";
import { businessNavSections, navItemFor } from "@/lib/nav-config";

/** A Business Management page the person's role does not open: why not, and the way back, as the
 * Portfolio does. Someone who sees Business Management (a Finance manager) is told about the page. */
export function BusinessRefused() {
  const session = useSession();
  const page = navItemFor(businessNavSections, usePathname(), useSearchParams())?.label;
  const what = page && seesBusiness(session.permissions) ? page : "Business Management";
  return <div className="mx-auto max-w-[800px] px-6 py-10">
    <EmptyState
      icon={ShieldAlert}
      title={`${what} is for the Owner and admins`}
      description={what === "Business Management"
        ? `It holds the company's overview, people and access, workspaces, settings and audit log. Your role (${roleLabel(session.role)}) does not include it; ask the Owner or an admin if you need something there.`
        : `Your role (${roleLabel(session.role)}) does not include it; ask the Owner or an admin if you need something there.`}
      action={<Button asChild size="sm"><Link href={homeForPermissions(session.permissions)}>Back to {session.tenant.name}</Link></Button>}
    />
  </div>;
}

/** A workspace the person's role does not open: which one and why not, in their own menus. */
export function WorkspaceRefused({ name }: { name: string }) {
  const session = useSession();
  return <div className="mx-auto max-w-[800px] px-6 py-10">
    <EmptyState
      icon={ShieldAlert}
      title={`Your role does not open ${name}`}
      description={`You are signed in to ${session.tenant.name} as ${roleLabel(session.role)}. Ask the Owner or an admin if you need something in ${name}.`}
      action={<Button asChild size="sm"><Link href={homeForPermissions(session.permissions)}>Back to your home page</Link></Button>}
    />
  </div>;
}
