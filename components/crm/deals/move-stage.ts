import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import type { Deal } from "@/lib/api/types";
import type { QuotePage } from "@/lib/api/quotes-types";

/** Winning closes the deal's open follow-ups, so it is asked first. */
export const confirmWon = (name: string) => window.confirm(`Mark "${name}" as won? Its open follow-ups close.`);

/** After a win from the board: says so when a quote of the deal still has no answer. */
async function remindOpenQuote(dealId: string, goTo: (href: string) => void) {
  const quotes = await api<QuotePage>(`/quotes?deal_id=${dealId}&limit=100`).catch(() => null);
  const open = quotes?.items.some((q) => q.status === "accepted") ? null : quotes?.items.find((q) => q.status === "sent");
  if (!open) return;
  toast.info(`Quote ${open.number} is still open. Did the customer accept it?`, {
    duration: 10_000,
    action: { label: "Answer", onClick: () => goTo(`/deals/${dealId}?workspace=crm-sales`) },
  });
}

/**
 * One click moves a deal to `stage`, the same way on the board, its drawer and the deal page. A
 * loss needs its reason, so `onLost` opens that screen's form instead of saving. `goTo` (the board)
 * opens a won deal whose quote has no answer; the deal page asks for it itself. True when the
 * server was asked (moved, or refused with a toast saying why), so the caller refreshes.
 */
export async function moveDealStage(deal: Deal, stage: string, label: string, onLost: () => void, goTo?: (href: string) => void): Promise<boolean> {
  if (deal.stage === stage) return false;
  if (stage === "lost") {
    onLost();
    return false;
  }
  if (stage === "won" && !confirmWon(deal.name)) return false;
  try {
    await api<Deal>(`/deals/${deal.id}`, {
      method: "PUT",
      body: JSON.stringify({ name: deal.name, amount: deal.amount, stage, expectedCloseAt: deal.expectedCloseAt, lostReason: "", version: deal.version }),
    });
    toast.success(`Moved to ${label}`);
    if (stage === "won" && goTo) void remindOpenQuote(deal.id, goTo);
  } catch (e) {
    toast.error(message(e));
  }
  return true;
}
