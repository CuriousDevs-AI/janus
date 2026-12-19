"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { useSession } from "@/components/auth/session-provider";
import { businessHome } from "@/lib/company/company";
import { seesBusiness } from "@/lib/access";

/** /business: the Business Overview. Anyone whose role does not open Business Management is told
 * why by the app shell (BusinessRefused) and never reaches this page. */
export default function Page() {
  const session = useSession();
  const router = useRouter();
  const allowed = seesBusiness(session.permissions);
  React.useEffect(() => {
    if (allowed) router.replace(businessHome);
  }, [allowed, router]);
  return <div className="min-h-full bg-background" />;
}
