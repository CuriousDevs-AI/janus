"use client";

import type { Deal } from "@/lib/api/types";
import type { PipelineStage } from "@/lib/hooks/use-pipeline-config";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { DealDetail } from "./deal-detail";

/**
 * The deal drawer on the Deals board: the same deal detail as the full page (DealDetail), in one
 * column, with the board's stage move. `writable` and the session props are kept for the board;
 * DealDetail reads the session itself.
 */
export function DealDetailSheet({ deal, open, onOpenChange, stages, onMove, onSaved, startLosing }: {
  deal: Deal; open: boolean; onOpenChange: (o: boolean) => void;
  stages: PipelineStage[]; writable: boolean;
  sessionUserId: string; sessionUserName: string;
  onMove: (stage: string) => void; onSaved: () => void;
  /** Opened by moving the deal to Lost on the board: the drawer asks why first. */
  startLosing?: boolean;
}) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="flex w-full max-w-2xl flex-col overflow-y-auto p-0">
        <SheetTitle className="sr-only">{deal.name}</SheetTitle>
        <DealDetail
          key={`${deal.id}-${deal.version}-${deal.stage}`}
          dealId={deal.id}
          variant="drawer"
          stages={stages}
          onMove={onMove}
          onSaved={onSaved}
          startLosing={startLosing}
        />
      </SheetContent>
    </Sheet>
  );
}
