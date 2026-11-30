"use client";

import * as React from "react";
import { AiPageShell } from "@/components/ai/ai-shell";
import { FilterChips, StatTile } from "@/components/shared/stat-tile";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { CompanyKeyButton } from "@/components/ai/company-key-button";
import { companyDay, formatDate, formatDateTime, formatNumber } from "@/lib/format";

type Usage = { id: string; date: string; provider: string; model: string; feature: string; status: "pending" | "succeeded" | "failed"; inputTokens: number | null; outputTokens: number | null; costUsd: string | null; errorCode: string | null; featureLabel?: string | null };
type Line = { name: string; calls: number; costUsd: string };
type Budget = { name: string; covers: string; spentUsd: string; capUsd: string };
type Summary = { month: string; calls: number; failed: number; tokens: number; costUsd: string; costEstimated: boolean; byModel: Line[]; byFeature: Line[]; budgets: Budget[]; recent: Usage[] };

const usd = (value: number) => `$${value > 0 && value < 1 ? value.toFixed(4) : value.toFixed(2)}`;
const words = (feature: string) => (feature.charAt(0).toUpperCase() + feature.slice(1)).replaceAll("_", " ");
/** This month and last, as the company's calendar has them. */
function months(): { value: string; label: string }[] {
  const [y, m] = companyDay().split("-").map(Number);
  const key = (year: number, month: number) => `${year}-${String(month).padStart(2, "0")}`;
  const last = m === 1 ? key(y - 1, 12) : key(y, m - 1);
  return [{ value: key(y, m), label: "This month" }, { value: last, label: formatDate(`${last}-01`, { month: "long" }) }];
}
const when = (iso: string) => formatDateTime(iso, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

/**
 * What the company's AI has cost, summed on the server over every call of the month, with the
 * monthly budgets that stop AI before it runs up a bill. Janus rules answers are free and not here.
 */
export function LiveUsage() {
  const company = useSession().tenant.name;
  const options = React.useMemo(() => months(), []);
  const [month, setMonth] = React.useState(options[0].value);
  const usage = useApi<Summary>(`/ai/usage/summary?month=${month}`);
  const s = usage.data;
  const thisMonth = month === options[0].value;
  return <AiPageShell page="usage" title="AI Usage & Cost"
    description={`What ${company}'s AI key has cost, every call counted, and how much of each monthly budget is left. Answers with Janus rules are free and are not counted here.`}
    actions={<FilterChips label="Month" value={month} options={options} onChange={setMonth} />}>
    <div className="flex flex-col gap-5">
      {usage.loading && !s ? <p className="text-sm text-muted-foreground">Reading usage…</p>
        : usage.error ? <p role="alert" className="text-sm text-danger">{usage.error}</p>
        : s && <>
          <div className="grid gap-3 sm:grid-cols-3">
            <StatTile label={thisMonth ? "Cost this month" : "Cost that month"} value={usd(Number(s.costUsd))} detail={s.costEstimated ? "Priced from token counts at the provider's published rates" : "No paid calls"} />
            <StatTile label="AI calls" value={formatNumber(s.calls)} detail={s.failed ? `${s.failed} failed` : "None failed"} tone={s.failed ? "warning" : undefined} />
            <StatTile label="Tokens" value={formatNumber(s.tokens)} detail="Read and written together" />
          </div>

          <section className="rounded-lg border border-border bg-surface p-4">
            <h2 className="text-sm font-semibold">Monthly budgets</h2>
            <p className="mt-0.5 text-xs text-muted-foreground">Each stops its AI for the rest of the month once used up, so a busy month cannot run up a bill. They start again on the 1st.</p>
            <ul className="mt-3 grid gap-4 lg:grid-cols-2">{s.budgets.map((budget) => {
              const spent = Number(budget.spentUsd), cap = Number(budget.capUsd);
              const pct = cap > 0 ? Math.min(100, (spent / cap) * 100) : 0;
              return <li key={budget.name} className="flex flex-col gap-1.5">
                <div className="flex items-baseline justify-between gap-3 text-sm"><span className="font-medium">{budget.name}</span><span className="tabular-nums text-muted-foreground">{usd(spent)} of {usd(cap)}</span></div>
                <div className="h-2 bg-surface-2" role="meter" aria-label={`${budget.name} used`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)}>
                  <div className={`h-full ${pct >= 100 ? "bg-danger" : pct >= 80 ? "bg-warning" : "bg-accent"}`} style={{ width: `${pct}%` }} />
                </div>
                <p className="text-[11px] leading-snug text-muted-foreground">{pct >= 100 ? "Used up for this month. " : ""}{budget.covers}</p>
              </li>;
            })}</ul>
          </section>

          {!s.calls ? <p className="rounded-lg border border-border bg-surface px-4 py-6 text-sm text-muted-foreground">No AI calls {thisMonth ? "this month yet" : "that month"}. Janus answers with its own rules for free; with the company&apos;s key (<CompanyKeyButton className="text-accent hover:underline">set it up</CompanyKeyButton>), each AI answer is counted here.</p>
            : <>
              <div className="grid gap-4 lg:grid-cols-2">{([["By model", s.byModel], ["By what it was used for", s.byFeature]] as const).map(([title, list]) => <section key={title} className="rounded-lg border border-border bg-surface p-4">
                <h2 className="text-sm font-semibold">{title}</h2>
                <ul className="mt-2 divide-y divide-border">{list.map((line) => <li key={line.name} className="flex items-center justify-between gap-3 py-2 text-sm"><span className="min-w-0 truncate">{line.name}</span><span className="shrink-0 tabular-nums text-muted-foreground">{formatNumber(line.calls)} · {usd(Number(line.costUsd))}</span></li>)}</ul>
              </section>)}</div>
              <section className="rounded-lg border border-border bg-surface p-4">
                <h2 className="text-sm font-semibold">Latest calls</h2>
                <ul className="mt-2 divide-y divide-border">{s.recent.map((row) => <li key={row.id} className="grid gap-x-4 gap-y-0.5 py-2 text-sm sm:grid-cols-[120px_minmax(0,1fr)_auto]">
                  <span className="text-xs text-muted-foreground">{when(row.date)}</span>
                  <span className="min-w-0 truncate">{row.featureLabel || words(row.feature)} · {row.model}{row.status === "failed" ? <span className="text-danger"> · failed{row.errorCode ? ` (${row.errorCode})` : ""}</span> : null}</span>
                  <span className="tabular-nums text-muted-foreground">{usd(Number(row.costUsd ?? 0))}</span>
                </li>)}</ul>
              </section>
            </>}
        </>}
    </div>
  </AiPageShell>;
}
