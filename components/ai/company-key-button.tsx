"use client";

import * as React from "react";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { companyKeyTarget, type CompanyKey } from "@/components/ai/company-key";
import { SetupModelDialog, usePortfolioApi, type PortfolioModels } from "@/features/portfolio";

/**
 * Sets up the company's AI key right where it is needed, in any workspace, with the same dialog
 * as Settings → AI: nobody is sent to Business Management to do it. Without the AI permission it
 * says who can.
 */
export function CompanyKeyButton({ children, className, onSaved }: { children: React.ReactNode; className?: string; onSaved?: () => void }) {
  const session = useSession();
  const manage = can(session, "ai:manage");
  const [open, setOpen] = React.useState(false);
  const keys = useApi<CompanyKey[]>(manage && open ? "/ai/credentials" : null);
  const catalog = usePortfolioApi<PortfolioModels>(manage && open ? "/portfolio/intelligence/models" : null);
  if (!manage) return <span className={className}>ask an owner or admin to add the company&apos;s AI key</span>;
  return <>
    <button type="button" className={className ?? "font-medium text-accent hover:underline"} onClick={() => setOpen(true)}>{children}</button>
    {open && catalog.data && keys.data && <SetupModelDialog models={catalog.data} target={companyKeyTarget(keys.data)} onClose={() => setOpen(false)} onSaved={() => { setOpen(false); onSaved?.(); }} />}
  </>;
}
