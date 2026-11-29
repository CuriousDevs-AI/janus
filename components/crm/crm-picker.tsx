"use client";

import * as React from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Building2 } from "lucide-react";
import { useWorkspace } from "@/components/layout/workspace-context";
import { useCrmContext } from "@/lib/hooks/use-crm-context";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

/**
 * The one CRM choice for every CRM & Sales page, shown in the top bar only when the company has
 * more than one CRM. A link's ?crm=<id> (or ?crm=all) sets it, so a shared link opens the same
 * CRM; choosing here updates the link of the page you are on.
 */
export function CrmPicker() {
  const { workspaceId } = useWorkspace();
  const { crms, multiCrm, selectedId, selectCrm } = useCrmContext();
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const fromLink = params.get("crm");

  React.useEffect(() => {
    if (!multiCrm || !fromLink) return;
    if (fromLink === "all") { if (selectedId !== null) selectCrm(null); return; }
    if (fromLink !== selectedId && crms.some((c) => c.id === fromLink)) selectCrm(fromLink);
  }, [fromLink, multiCrm, crms, selectedId, selectCrm]);

  if (workspaceId !== "crm-sales" || !multiCrm) return null;

  const choose = (value: string) => {
    selectCrm(value === "all" ? null : value);
    if (params.has("crm")) {
      const next = new URLSearchParams(params.toString());
      next.set("crm", value);
      next.delete("after");
      router.replace(`${pathname}?${next.toString()}`, { scroll: false });
    }
  };

  return (
    <Select value={selectedId ?? "all"} onValueChange={choose}>
      <SelectTrigger className="h-8 w-auto max-w-[44vw] gap-1.5 text-xs sm:max-w-[220px]" aria-label="CRM shown on these pages">
        <Building2 className="size-3.5 shrink-0 text-muted-foreground" />
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="all">All CRMs</SelectItem>
        {crms.map((crm) => (
          <SelectItem key={crm.id} value={crm.id}>{crm.name}</SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** The chosen CRM's name for a page's description, e.g. "Leads in Retail CRM". */
export function useCrmLabel(): string | null {
  const { multiCrm, activeCrm } = useCrmContext();
  if (!multiCrm) return null;
  return activeCrm ? activeCrm.name : "all CRMs";
}
