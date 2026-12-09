import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import type { Deal } from "@/lib/api/types";

/**
 * One click moves a deal to `stage`, the same way on the board, its drawer and the deal page. A
 * loss needs its reason, so `onLost` opens that screen's form instead of saving. True when the
 * server was asked (moved, or refused with a toast saying why), so the caller refreshes.
 */
export async function moveDealStage(deal: Deal, stage: string, label: string, onLost: () => void): Promise<boolean> {
  if (deal.stage === stage) return false;
  if (stage === "lost") {
    onLost();
    return false;
  }
  try {
    await api<Deal>(`/deals/${deal.id}`, {
      method: "PUT",
      body: JSON.stringify({ name: deal.name, amount: deal.amount, stage, expectedCloseAt: deal.expectedCloseAt, lostReason: "", version: deal.version }),
    });
    toast.success(`Moved to ${label}`);
  } catch (e) {
    toast.error(message(e));
  }
  return true;
}
