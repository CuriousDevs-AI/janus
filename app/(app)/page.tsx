"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { useSession } from "@/components/auth/session-provider";
import { startPage } from "@/components/layout/workspace-context";

/** "/": the workspace the person last worked in, or their role's start page (never a page their
 * role cannot open, such as CRM for someone without it). */
export default function Page() {
  const session = useSession();
  const router = useRouter();
  React.useEffect(() => {
    router.replace(startPage(session.permissions, session.tenants));
  }, [router, session.permissions, session.tenants]);
  return <div className="min-h-full bg-background" />;
}
