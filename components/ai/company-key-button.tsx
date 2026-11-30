"use client";

import * as React from "react";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { companyKeyTarget, type CompanyKey } from "@/components/ai/company-key";
import { GuidedAiSetup, announceAiChanged } from "@/components/ai/ai-setup";
import { SetupModelDialog, usePortfolioApi, type PortfolioModels } from "@/features/portfolio";

/**
 * Turns on the company's AI right where it is needed, in any workspace: the guided setup (a free
 * key, a model picked for it), with paid and other providers one click away. Nobody is sent to
 * Business Management to do it. Without the AI permission it says who can.
 */
export function CompanyKeyButton({ children, className, onSaved }: { children: React.ReactNode; className?: string; onSaved?: () => void }) {
  const session = useSession();
  const manage = can(session, "ai:manage");
  const [open, setOpen] = React.useState<"guided" | "other" | null>(null);
  const keys = useApi<CompanyKey[]>(manage && open === "other" ? "/ai/credentials" : null);
  const catalog = usePortfolioApi<PortfolioModels>(manage && open === "other" ? "/portfolio/intelligence/models" : null);
  if (!manage) return <span className={className}>ask an owner or admin to turn on AI</span>;
  const saved = () => { setOpen(null); announceAiChanged(); onSaved?.(); };
  return <>
    <button type="button" className={className ?? "font-medium text-accent hover:underline"} onClick={() => setOpen("guided")}>{children}</button>
    {open === "guided" && <GuidedAiSetup onClose={() => setOpen(null)} onDone={saved} onOtherProviders={() => setOpen("other")} />}
    {open === "other" && catalog.data && keys.data && <SetupModelDialog models={catalog.data} target={companyKeyTarget(keys.data)} onClose={() => setOpen(null)} onSaved={saved} />}
  </>;
}
