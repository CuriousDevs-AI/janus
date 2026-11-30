"use client";

import * as React from "react";
import Link from "next/link";
import { AiNoCompany, AiPageShell } from "@/components/ai/ai-shell";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { FilterChips } from "@/components/shared/stat-tile";
import { Advisor, Intelligence, KnowledgeCard, usePortfolioApi, WorkInbox, type PortfolioPeriodKey, type PortfolioSummary } from "@/features/portfolio";

/** The three things Janus Intelligence does for one business. Older links to the earlier sections
 * still land on the one that does that job now. */
const views = [
  { value: "ask", label: "Ask Janus" },
  { value: "advisor", label: "Advisor" },
  { value: "todo", label: "What needs you" },
  { value: "knowledge", label: "What Janus knows" },
] as const;
type View = (typeof views)[number]["value"];
const earlier: Record<string, View> = { chat: "ask", memory: "ask", history: "ask", insights: "advisor", performance: "advisor", risks: "advisor", planning: "advisor", forecasts: "advisor", recommendations: "advisor" };
export const intelligenceView = (requested: string | null): View => views.find((item) => item.value === requested)?.value ?? earlier[requested ?? ""] ?? "ask";

const periods: { value: PortfolioPeriodKey; label: string }[] = [
  { value: "month", label: "This month" },
  { value: "quarter", label: "This quarter" },
  { value: "fy", label: "This financial year" },
];

/**
 * Janus Intelligence for the company open now: questions answered from its own records (free with
 * Janus rules, or with a model the Owner set up), what needs someone to act, and a summary of the
 * facts and documents Janus may use (managed on the Knowledge page). It is the Portfolio's Janus, limited to this one company.
 */
export function JanusIntelligence({ requested }: { requested: string | null }) {
  const view = intelligenceView(requested);
  const [period, setPeriod] = React.useState<PortfolioPeriodKey>("month");
  const session = useSession();
  // It reads this company's own figures (the Portfolio summary of this one company), which the
  // server gives to roles holding portfolio:read.
  const allowed = can(session, "portfolio:read");
  const summary = usePortfolioApi<PortfolioSummary>(allowed ? `/portfolio/summary?period=${period}&company=current` : null, { keepPrevious: true });
  const company = summary.data?.companies.find((item) => item.current);

  return <AiPageShell page="assistant" title="Janus Intelligence"
    description={view === "ask" ? `Ask about ${company?.name ?? "your business"} in plain words. Janus answers from its records and shows the figure behind each answer.`
      : view === "advisor" ? `Janus as your business advisor: how each part of ${company?.name ?? "the business"} stands, what it sees and why it matters, what went wrong this week, and a 30-day plan it keeps and checks.`
      : view === "todo" ? "Everything waiting on someone, most urgent first: overdue money, approvals, filings and late work. Open one to deal with it."
      : "A summary of what Janus may use beside your records: facts you told it, documents you added and the plan you keep in Advisor. Add, approve or remove them on the Knowledge page. Janus never remembers anything on its own."}
    actions={view === "ask" ? <FilterChips label="Period" value={period} options={periods} onChange={setPeriod} /> : undefined}>
    <nav className="flex w-fit max-w-full gap-1 overflow-x-auto rounded-lg bg-surface-2 p-1" aria-label="Janus Intelligence sections">
      {views.map((item) => <Link key={item.value} replace scroll={false} href={`/ai?workspace=business&view=${item.value}`} aria-current={item.value === view ? "page" : undefined}
        className={`shrink-0 rounded-sm px-3 py-2 text-xs transition-colors ${item.value === view ? "bg-surface font-medium text-foreground shadow-sm" : "text-muted-foreground hover:bg-surface/70 hover:text-foreground"}`}>{item.label}</Link>)}
    </nav>
    {!allowed ? <p className="rounded-lg border border-border bg-surface px-4 py-3 text-sm text-muted-foreground">Janus Intelligence for the business answers from the company&apos;s figures, which your role does not include. Ask the Owner if you need them.</p>
      : summary.error && !summary.data ? <p role="alert" className="rounded-lg border border-danger/30 bg-danger/10 px-4 py-3 text-sm text-danger">Janus could not read this company&apos;s records: {summary.error}</p>
      : !company ? <AiNoCompany loading={summary.loading} onRetry={summary.reload} />
      : view === "ask" ? <Intelligence list={[company]} company={company} period={summary.data?.period} offset={290} workspace="business" />
      : view === "advisor" ? <Advisor company={company} />
      : view === "todo" ? <WorkInbox list={[company]} />
      : <KnowledgeCard list={[company]} bare />}
  </AiPageShell>;
}
