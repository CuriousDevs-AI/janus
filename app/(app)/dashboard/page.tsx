"use client";

/**
 * The CRM Overview: what needs doing today and how this month is going, for the person's own
 * scope (a rep their own work, a manager their team's, the owner everyone's). Every figure comes
 * from the CRM analytics engine, the same as Sales Analytics, so the two never disagree; nothing
 * is computed from downloaded lists. Each figure opens the records behind it.
 */
import * as React from "react";
import Link from "next/link";
import { ArrowUpRight, RefreshCw } from "lucide-react";
import { useSession } from "@/components/auth/session-provider";
import { PageHeader } from "@/components/shared/page-header";
import { SourceBadge } from "@/components/shared/source-badge";
import { Button } from "@/components/ui/button";
import { useApi } from "@/lib/api/use-api";
import { useCrmContext } from "@/lib/hooks/use-crm-context";
import type { ActivitySummary, Lead } from "@/lib/api/types";
import type { AnalyticsMeta, AnalyticsPipeline, AnalyticsResponse, AnalyticsSummary } from "@/lib/api/analytics-types";
import { formatRelativeTime, cn } from "@/lib/utils";
import { VizStyles, BarList } from "@/components/analytics/sales/charts";
import { filterQuery, presetRange, rangeLabel, type AnalyticsFilters } from "@/components/analytics/sales/filters";
import { HIDDEN_FOR_ROLE, count, inr, minutes, pct, pipelineBasis } from "@/components/analytics/sales/format";
import { useFieldAccess } from "@/lib/field-access";
import { AnalyticsProvider, Card, Definition, DrillLink, Kpi, type DrillTarget } from "@/components/analytics/sales/kit";
import { FunnelCard, LossesCard, RepsCard } from "@/components/analytics/sales/sales-analytics";
import { companyDay } from "@/lib/format";
import { PinnedReport } from "@/components/reports/report-builder";
import type { SavedReport } from "@/lib/api/report-builder-types";

/** The same days of last month as this month so far (1st to today, or to last month's end). */
function sameDaysLastMonth(from: string, to: string): [string, string] {
  const [y, m] = from.split("-").map(Number);
  const prevStart = new Date(Date.UTC(y, m - 2, 1));
  const prevEnd = new Date(Date.UTC(y, m - 1, 0));
  const day = Math.min(Number(to.slice(8, 10)), prevEnd.getUTCDate());
  const start = prevStart.toISOString().slice(0, 10);
  return [start, `${start.slice(0, 8)}${String(day).padStart(2, "0")}`];
}

export default function DashboardPage() {
  const session = useSession();
  const crm = useCrmContext();
  const meta = useApi<AnalyticsMeta>("/crm/analytics/meta");
  // A role that hides deal value gets counts only; the server sends no money.
  const valueHidden = useFieldAccess().hidden("amount");
  const today = meta.data?.today ?? companyDay();
  const [from, to] = presetRange("this_month", today);
  const filters: AnalyticsFilters = React.useMemo(() => ({ from, to, cmp: "none", owner: [], source: [], channel: [] }), [from, to]);
  const crmId = crm.multiCrm ? crm.selectedId : null;
  const query = filterQuery(filters, crmId);
  const [lastFrom, lastTo] = sameDaysLastMonth(from, to);
  const lastQuery = filterQuery({ ...filters, from: lastFrom, to: lastTo }, crmId);

  const summary = useApi<AnalyticsSummary>(meta.data ? `/crm/analytics/summary?${query}` : null);
  const before = useApi<AnalyticsSummary>(meta.data ? `/crm/analytics/summary?${lastQuery}` : null);
  const response = useApi<AnalyticsResponse>(meta.data ? `/crm/analytics/response?${query}` : null);
  const pipeline = useApi<AnalyticsPipeline>(meta.data ? `/crm/analytics/pipeline?${query}` : null);
  const recent = useApi<Lead[]>(`/leads?limit=6${crm.crmParam}`);
  // "You or your team": the tasks of everyone this person may see (a rep: their own), in this CRM.
  const tasks = useApi<ActivitySummary>(`/activities/summary?scope=all${crm.crmParam}`);
  // Reports this person pinned from CRM & Sales → Reports, worked out for them.
  const pinned = useApi<SavedReport[]>("/crm/report-builder/reports?pinned=true");

  const reloads = [meta.reload, summary.reload, before.reload, response.reload, pipeline.reload, recent.reload, tasks.reload];
  const reloadAll = () => reloads.forEach((reload) => reload());
  // Only what changes during the day (what needs doing, this month's headline figures) refreshes
  // by itself, every five minutes while the tab is visible; the rest refreshes on Refresh.
  const live = [summary.reload, tasks.reload];
  const latest = React.useRef(live);
  React.useEffect(() => { latest.current = live; });
  React.useEffect(() => {
    const timer = setInterval(() => { if (!document.hidden) latest.current.forEach((reload) => reload()); }, 300_000);
    return () => clearInterval(timer);
  }, []);

  const s = summary.data;
  const b = before.data;
  const r = response.data;
  const loading = !s && (summary.loading || meta.loading);
  const lastWords = `${rangeLabel(lastFrom, lastTo)}`;
  return (
    <AnalyticsProvider meta={meta.data} filters={filters} query={query} crmId={crmId}>
      <VizStyles />
      <div className="viz-root mx-auto flex w-full max-w-[1400px] flex-col gap-5 px-4 py-6 sm:px-6">
        <PageHeader
          title="CRM Overview"
          description={`${crm.multiCrm ? (crm.activeCrm ? crm.activeCrm.name : `${session.tenant.name}, all CRMs`) : session.tenant.name}: this month so far, ${rangeLabel(from, to)}, against the same days last month.`}
          actions={<div className="flex items-center gap-2">
            <Button size="sm" variant="secondary" onClick={reloadAll}><RefreshCw className={cn("size-3.5", summary.loading && s && "animate-spin")} />Refresh</Button>
            <Button size="sm" asChild><Link href="/analytics?workspace=crm-sales">Sales Analytics<ArrowUpRight className="size-3.5" /></Link></Button>
          </div>}
        />
        {(summary.error || meta.error) && <p role="alert" className="border border-danger/30 bg-danger/5 px-4 py-2.5 text-sm text-danger">The figures could not be read: {summary.error ?? meta.error}. <button type="button" onClick={reloadAll} className="underline">Try again</button></p>}

        <div className={cn("grid grid-cols-2 gap-2 lg:grid-cols-4", summary.loading && s && "opacity-60")}>
          <Kpi label="New leads" definition="leads_in" loading={loading} value={count(s?.current.leadsIn)} numeric={s?.current.leadsIn} previous={b?.current.leadsIn} previousText={`${count(b?.current.leadsIn)} (${lastWords})`} drill={{ metric: "leads_in", title: "New leads this month" }} previousRange={{ from: lastFrom, to: lastTo }} />
          <Kpi label="Contacted ≤ 1 h" definition="contacted_fast" loading={loading} value={pct(s?.current.contactedFastPct)} numeric={s?.current.contactedFastPct} previous={b ? b.current.contactedFastPct : undefined} previousText={`${pct(b?.current.contactedFastPct)} (${lastWords})`} drill={{ metric: "contacted_fast", title: "Contacted within 1 hour" }} previousRange={{ from: lastFrom, to: lastTo }} />
          <Kpi label="Deals won" definition="deals_won" loading={loading} value={count(s?.current.dealsWon)} numeric={s?.current.dealsWon} previous={b?.current.dealsWon} previousText={`${count(b?.current.dealsWon)} (${lastWords})`} drill={{ metric: "deals_won", title: "Deals won this month" }} previousRange={{ from: lastFrom, to: lastTo }} />
          {valueHidden ? <Kpi label="Won value" definition="won_value" loading={loading} value={HIDDEN_FOR_ROLE} detail={s ? `${count(s.current.dealsWon)} won this month` : undefined} drill={{ metric: "won_value", title: "Deals won this month" }} /> : <Kpi label="Won value" definition="won_value" loading={loading} value={inr(s?.current.wonValue)} numeric={s ? Number(s.current.wonValue) : null} previous={b ? Number(b.current.wonValue) : undefined} previousText={`${inr(b?.current.wonValue)} (${lastWords})`} drill={{ metric: "won_value", title: "Won value this month" }} previousRange={{ from: lastFrom, to: lastTo }} />}
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="Next actions" description="What is waiting on you or your team right now.">
            <ul className="divide-y divide-border">
              <ActionRow label="Tasks overdue / due today" value={tasks.data ? `${count(tasks.data.overdue)} / ${count(tasks.data.today)}` : "—"} warn={(tasks.data?.overdue ?? 0) > 0} href="/activities?bucket=overdue&scope=all&workspace=crm-sales" />
              <ActionRow label="New leads not yet contacted" definition="not_contacted" value={count(s?.current.notContacted)} warn={(s?.current.notContacted ?? 0) > 0} drill={{ metric: "not_contacted", title: "Not yet contacted" }} />
              <ActionRow label="Overdue lead follow-ups" definition="overdue_followups" value={count(s?.now.overdueFollowUps)} warn={(s?.now.overdueFollowUps ?? 0) > 0} drill={{ metric: "overdue_followups", title: "Overdue follow-ups" }} />
              <ActionRow label="Customers waiting for a reply" definition="waiting_now" value={count(r?.waitingNow)} warn={(r?.waitingNow ?? 0) > 0} drill={{ metric: "waiting_now", title: "Waiting for a reply now" }} />
              <ActionRow label="Open deals past their close date" value={count(pipeline.data?.slipped)} warn={(pipeline.data?.slipped ?? 0) > 0} drill={{ metric: "slipped", title: "Close date passed" }} />
            </ul>
          </Card>
          <Card title="Response" description={`This month. Clock time, India.`} loading={!r && response.loading} error={response.error} onRetry={response.reload}>
            {r && <div className="grid grid-cols-3 gap-3">
              <ResponseFigure label="Speed to lead" definition="speed_to_lead" value={minutes(r.current.speedMedianMinutes)} detail={`${count(r.current.touched)} of ${count(r.current.leadsIn)} new leads got a first call or message`} />
              <ResponseFigure label="Chat first reply" definition="frt" value={minutes(r.current.frtMedianMinutes)} detail={`${count(r.current.firstWaits)} new chats`} />
              <ResponseFigure label="Target met" definition="sla_met" value={pct(r.current.slaMetPct)} detail={r.current.slaMeasured ? `${count(r.current.slaMet)} of ${count(r.current.slaMeasured)}` : "No reply target set"} />
            </div>}
            {r && <Link href="/analytics?workspace=crm-sales&tab=response" className="mt-4 inline-block text-xs font-medium text-accent hover:underline">Response by person</Link>}
          </Card>
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <FunnelCard />
          <RepsCard top={5} />
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="Recent leads" description="The newest enquiries." loading={!recent.data && recent.loading} error={recent.error} onRetry={recent.reload} empty={recent.data && recent.data.length === 0 ? "No leads yet. Connect a source to capture the first enquiry." : false}
            action={<Button asChild size="sm" variant="ghost"><Link href="/leads?workspace=crm-sales">All leads</Link></Button>}>
            <ul className="-mx-2 divide-y divide-border">{(recent.data ?? []).map((lead) => (
              <li key={lead.id}><Link href={`/leads/${lead.id}?workspace=crm-sales`} className="flex items-center justify-between gap-4 px-2 py-2.5 hover:bg-surface-2">
                <div className="min-w-0"><p className="truncate text-sm font-medium">{lead.contactName || `Lead #${lead.id}`}</p><p className="mt-0.5 flex items-center gap-1.5 text-xs text-muted-foreground"><SourceBadge source={lead.source} /> · {lead.stage}</p></div>
                <span className="shrink-0 text-xs text-muted-foreground">{formatRelativeTime(lead.createdAt)}</span>
              </Link></li>
            ))}</ul>
          </Card>
          <Card title="Open pipeline by stage" definition="open_pipeline" description={s ? [valueHidden ? `${count(s.now.openDeals)} open ${s.now.openDeals === 1 ? "deal" : "deals"} · value ${HIDDEN_FOR_ROLE.toLowerCase()}` : `${count(s.now.openDeals)} open ${s.now.openDeals === 1 ? "deal" : "deals"} · ${inr(s.now.openValue, true)} · weighted ${inr(s.now.weightedValue, true)}`, pipelineBasis(meta.data?.scope, s.now.unassignedIncluded)].filter(Boolean).join(". ") : "As of now, before GST."}
            loading={!pipeline.data && pipeline.loading} error={pipeline.error} onRetry={pipeline.reload} empty={pipeline.data && pipeline.data.stages.length === 0 ? "No open deals right now." : false}
            action={<Button asChild size="sm" variant="ghost"><Link href="/deals?workspace=crm-sales">All deals</Link></Button>}>
            {pipeline.data && <BarList format={(n) => valueHidden ? count(n) : inr(n, true)} rows={pipeline.data.stages.map((st) => ({ key: st.stage, label: st.label, value: valueHidden ? st.deals : Number(st.value), note: `${count(st.deals)} ${st.deals === 1 ? "deal" : "deals"}`, drill: { metric: "stage", bucket: st.stage, title: `Open at ${st.label}` } }))} />}
          </Card>
        </div>

        <LossesCard top={5} />

        {pinned.data && pinned.data.length > 0 && <div className="grid gap-4 lg:grid-cols-2">
          {pinned.data.map((report) => <PinnedReport key={report.id} report={report} />)}
        </div>}
      </div>
    </AnalyticsProvider>
  );
}

function ActionRow({ label, value, warn, drill, href, definition }: { label: string; value: string; warn?: boolean; drill?: DrillTarget; href?: string; definition?: string }) {
  const tone = cn("text-sm font-semibold", warn && "text-amber-700 dark:text-amber-400");
  // The number's link covers the whole row (one tab stop, labelled by the row); the definition's
  // own button stays above it.
  const cover = cn(tone, "after:absolute after:inset-0 focus-visible:outline-none focus-visible:ring-0");
  const opens = Boolean(drill || href);
  return (
    <li className={cn("relative flex items-center justify-between gap-3 py-2.5", opens && "cursor-pointer hover:bg-surface-2/50 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-accent")}>
      <span className="flex min-w-0 items-center gap-1.5 text-sm"><span className="truncate">{label}</span>{definition && <span className="relative z-10"><Definition id={definition} /></span>}</span>
      {drill ? <DrillLink target={drill} className={cover} label={`${label}: ${value}`}>{value}</DrillLink> : href ? <Link href={href} aria-label={`${label}: ${value}`} className={cover}>{value}</Link> : <span className={tone}>{value}</span>}
    </li>
  );
}

function ResponseFigure({ label, definition, value, detail }: { label: string; definition: string; value: string; detail: string }) {
  return (
    <div className="min-w-0">
      <p className="flex items-center gap-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground"><span className="truncate">{label}</span><Definition id={definition} /></p>
      <p className="mt-1 text-lg font-semibold tabular-nums">{value}</p>
      <p className="text-xs text-muted-foreground">{detail}</p>
    </div>
  );
}
