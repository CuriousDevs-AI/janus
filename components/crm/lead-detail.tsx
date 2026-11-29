"use client";

import type { Lead } from "@/lib/api/types";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { LeadDetailView } from "./lead-detail-view";

/**
 * The lead drawer on the Leads list: the same lead detail as the full page (LeadDetailView),
 * laid out in one column.
 */
export function LeadDetailDrawer({
  lead,
  open,
  onOpenChange,
  onUpdated,
}: {
  lead: Lead | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onUpdated?: () => void;
}) {
  if (!lead) return null;

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="flex w-full flex-col overflow-y-auto p-0 sm:max-w-xl">
        <SheetTitle className="sr-only">{lead.contactName || lead.phone || lead.email || "Lead"}</SheetTitle>
        <LeadDetailView key={lead.id} leadId={lead.id} variant="drawer" onUpdated={onUpdated} />
      </SheetContent>
    </Sheet>
  );
}
