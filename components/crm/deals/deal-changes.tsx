import type { DealEvent } from "@/lib/api/types";
import { DEAL_TYPES, FORECAST } from "@/components/crm/deals/deal-form";
import { lostWords } from "@/lib/crm/lost-reasons";
import { dealStageMeta } from "@/lib/status-meta";
import { formatCurrencyINR } from "@/lib/utils";
import { formatDate } from "@/lib/format";

function stageWord(stage: unknown) {
  const key = String(stage) as keyof typeof dealStageMeta;
  return dealStageMeta[key]?.label ?? String(stage);
}

/** Why the server moved a deal's value by itself (deals.set_amount `reason`), in the words the History shows. */
const VALUE_REASONS: Record<string, string> = { line_items: "the total of the pricing lines" };

const QUOTE_STATUS: Record<string, string> = { accepted: "accepted", rejected: "declined", cancelled: "cancelled", sent: "sent" };
const money = (v: unknown) => (Number.isFinite(Number(v)) ? formatCurrencyINR(Number(v), false) : null);
const labelOf = (list: { value: string; label: string }[], v: unknown) => list.find((o) => o.value === v)?.label ?? String(v).replace(/_/g, " ");

/** What one row says in a History title. */
function rowTitle(event: DealEvent): string {
  const d = event.details;
  const quote = `Quote ${d.number ?? ""}`.trim();
  switch (event.action) {
    case "deal.created": return "Deal created";
    case "deal.won": return money(d.amount) ? `Won · ${money(d.amount)}` : "Won";
    case "deal.lost": return "Lost";
    case "deal.reopened": return `Reopened (was ${stageWord(d.from)})`;
    case "deal.stage_changed": return `Stage: ${stageWord(d.from)} → ${stageWord(d.to)}`;
    case "deal.amount_changed": return "Value changed";
    case "deal.close_date_changed": return "Expected close changed";
    case "deal.owner_changed": return "Owner changed";
    case "deal.splits_changed": return "Credit split changed";
    case "deal.details_changed": return "Details changed";
    case "activity.withdrawn": return "Follow-ups closed";
    case "quote.created": return `${quote} created`;
    case "quote.revised": return `${quote} revised`;
    case "quote.status_changed": return `${quote} ${QUOTE_STATUS[String(d.status)] ?? String(d.status)}`;
    case "quote.hsn_corrected": return `${quote}: HSN/SAC corrected`;
    case "quote.approval_requested": return `Discount approval asked on ${quote}`;
    case "quote.approved": return `Discount approved on ${quote}`;
    case "quote.approval_rejected": return `Discount refused on ${quote}`;
  }
  return d.from_stage && d.to_stage && d.from_stage !== d.to_stage ? `Stage: ${stageWord(d.from_stage)} → ${stageWord(d.to_stage)}` : "Deal updated";
}

// Which row of one change names it: the decision, then the stage move, then the rest.
const TITLE_ORDER = ["deal.created", "deal.won", "deal.lost", "deal.reopened", "deal.stage_changed", "deal.updated"];
const DECIDED = new Set(TITLE_ORDER.slice(1, 4));
const rank = (event: DealEvent) => {
  const at = TITLE_ORDER.indexOf(event.action);
  return at < 0 ? TITLE_ORDER.length : at;
};

/** What one row of a change adds under its title. */
function rowLines(event: DealEvent, head: DealEvent): string[] {
  const d = event.details;
  const lines: string[] = [];
  const day = (v: unknown) => (v ? formatDate(String(v), undefined, "none") : "none");
  // A win, loss or reopening is titled by what it was; the stage it moved from goes beneath.
  const decided = DECIDED.has(head.action);
  const stageLine = (from: unknown, to: unknown) => `Stage changed from ${stageWord(from)} to ${stageWord(to)}`;
  switch (event.action) {
    case "deal.created":
      if (d.name) lines.push(`Deal: ${d.name}`);
      if (money(d.amount)) lines.push(`Value: ${money(d.amount)}`);
      if (d.stage) lines.push(`Stage: ${stageWord(d.stage)}`);
      if (d.expected_close_at) lines.push(`Close date: ${day(d.expected_close_at)}`);
      break;
    case "deal.stage_changed":
      if (decided) lines.push(stageLine(d.from, d.to));
      break;
    case "deal.amount_changed":
      // Only a value the server set by itself; an edit's change is on its deal.updated.
      if (d.reason && money(d.from) && money(d.to)) lines.push(`Value changed from ${money(d.from)} to ${money(d.to)}${VALUE_REASONS[String(d.reason)] ? `: ${VALUE_REASONS[String(d.reason)]}` : ""}`);
      break;
    case "deal.splits_changed":
      lines.push(`From ${d.from || "no split"} to ${d.to || "no split"}`);
      break;
    case "activity.withdrawn":
      // Closed by the change it is part of (a win, a loss), or on its own with its reason.
      lines.push(event === head ? `${d.subjects} (${String(d.why).replace(/\.$/, "")})` : `Follow-ups closed: ${d.subjects}`);
      break;
    case "deal.close_date_changed":
      lines.push(`Expected close changed from ${day(d.from)} to ${day(d.to)}`);
      break;
    case "deal.details_changed":
      if (d.deal_type) lines.push(`Type: ${labelOf(DEAL_TYPES, d.deal_type)}`);
      if (d.forecast_category) lines.push(`Forecast: ${labelOf(FORECAST, d.forecast_category)}`);
      if (d.next_step) lines.push(`Next step: ${d.next_step}`);
      break;
    case "deal.updated":
      if (decided && d.from_stage && d.to_stage && d.from_stage !== d.to_stage) lines.push(stageLine(d.from_stage, d.to_stage));
      if (d.from_name && d.to_name && d.from_name !== d.to_name) lines.push(`Name changed from "${d.from_name}" to "${d.to_name}"`);
      if (money(d.from_amount) && money(d.to_amount) && d.from_amount !== d.to_amount)
        lines.push(`Value changed from ${money(d.from_amount)} to ${money(d.to_amount)}${d.amount_from_quote ? `: the accepted quote ${d.amount_from_quote}, before GST` : ""}`);
      if (d.from_expected_close_at !== undefined && d.to_expected_close_at !== undefined && d.from_expected_close_at !== d.to_expected_close_at)
        lines.push(`Expected close changed from ${day(d.from_expected_close_at)} to ${day(d.to_expected_close_at)}`);
      if (d.lost_category || d.lost_reason) lines.push(`Lost reason: ${lostWords(String(d.lost_category || ""), String(d.lost_reason || ""))}`);
      break;
  }
  return lines;
}

export interface DealChange { id: string; title: string; lines: string[]; createdAt: string; userId: string | null; userName: string | null }

/**
 * One change to a deal writes several rows in one transaction (the edit, its stage move, the win
 * or loss, the quote accepted that won it …); the History says each change once: titled by its
 * most telling row, with what the others add beneath.
 */
export function dealChanges(events: DealEvent[]): DealChange[] {
  const groups: DealEvent[][] = [];
  for (const event of events) {
    const group = groups.at(-1);
    if (group && group[0].createdAt === event.createdAt && group[0].userId === event.userId) group.push(event);
    else groups.push([event]);
  }
  return groups.map((group) => {
    const head = group.reduce((best, event) => (rank(event) < rank(best) ? event : best));
    const lines = new Set(group.flatMap((event) => rowLines(event, head)));
    return { id: head.id, title: rowTitle(head), lines: [...lines], createdAt: head.createdAt, userId: head.userId, userName: head.userName };
  });
}

export function ChangeLines({ lines }: { lines: string[] }) {
  if (lines.length === 0) return null;
  return <ul className="mt-1 space-y-0.5">{lines.map((line) => <li key={line} className="text-xs text-muted-foreground">• {line}</li>)}</ul>;
}
