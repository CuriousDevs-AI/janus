"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ShieldAlert } from "lucide-react";
import { useSession } from "@/components/auth/session-provider";
import { EmptyState } from "@/components/shared/empty-state";
import { Button } from "@/components/ui/button";
import { businessHome } from "@/lib/company";
import { homeForPermissions, managesBusiness, roleLabel } from "@/lib/access";

/** /business: the Business Overview for those who manage the business; for anyone else, why not
 * and the way back, as the Portfolio does. */
export default function Page() {
  const session = useSession();
  const router = useRouter();
  const allowed = managesBusiness(session.permissions);
  React.useEffect(() => {
    if (allowed) router.replace(businessHome);
  }, [allowed, router]);
  if (allowed) return <div className="min-h-full bg-background" />;
  return <div className="mx-auto max-w-[800px] px-6 py-10">
    <EmptyState
      icon={ShieldAlert}
      title="Business Management is for the Owner and admins"
      description={`It holds the company's overview, people and access, workspaces, settings and audit log. Your role (${roleLabel(session.role)}) does not include it; ask the Owner or an admin if you need something there.`}
      action={<Button asChild size="sm"><Link href={homeForPermissions(session.permissions)}>Back to {session.tenant.name}</Link></Button>}
    />
  </div>;
}
