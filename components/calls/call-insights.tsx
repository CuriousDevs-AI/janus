"use client";

import * as React from "react";
import Link from "next/link";
import { Loader2, PhoneCall } from "lucide-react";
import { useApi } from "@/lib/api/use-api";
import { can } from "@/lib/permissions";
import { formatDate } from "@/lib/format";
import { useSession } from "@/components/auth/session-provider";
import { EmptyState } from "@/components/shared/empty-state";
import { FilterChips, StatTile } from "@/components/shared/stat-tile";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { clock } from "@/components/calls/call-recordings";

/**
 * CRM & Sales → Call Insights (/v1/call-intel/insights): calls, connect rate, talk time and
 * average length per rep, the trackers heard most, the customers' mood, and the weekly trend.
 * A rep sees only their own calls; a manager their team's; an admin everyone's.
 */

interface RepRow {
  userId: string | null; name: string; calls: number; connected: number; connectRate: number | null; talkSeconds: number;
  averageSeconds: number | null; analysed: number; agentTalkPercent: number | null; questionsPerCall: number | null;
}
interface InsightsOut {
  days: number; since: string; seesTeam: boolean;
  /** Talk time and average are over connected calls that have a length; null when none has one. */
  totals: { calls: number; connected: number; connectRate: number | null; talkSeconds: number | null; averageSeconds: number | null; analysed: number };
  reps: RepRow[]; trackers: { name: string; count: number }[];
  sentiment: { positive: number; neutral: number; negative: number };
  weeks: { week: string; calls: number; connected: number; connectRate: number | null }[];
}
type Period = "7" | "30" | "90";

function hours(seconds: number) {
  if (seconds < 3600) return `${Math.round(seconds / 60)} min`;
  return `${(seconds / 3600).toFixed(1)} h`;
}

export function CallInsights() {
  const session = useSession();
  const [days, setDays] = React.useState<Period>("30");
  const [rep, setRep] = React.useState<string>("all");
  const query = `/call-intel/insights?days=${days}${rep !== "all" ? `&rep=${rep}` : ""}`;
  const data = useApi<InsightsOut>(query);
  const everyone = useApi<InsightsOut>(`/call-intel/insights?days=${days}`);
  const page = data.data;
  const reps = (everyone.data?.reps ?? []).filter((r) => r.userId);
  const maxWeek = Math.max(1, ...(page?.weeks ?? []).map((w) => w.calls));
  const moods = page ? page.sentiment.positive + page.sentiment.neutral + page.sentiment.negative : 0;

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-center gap-3">
        <FilterChips<Period> label="Period" value={days} onChange={setDays}
          options={[{ value: "7", label: "Last 7 days" }, { value: "30", label: "Last 30 days" }, { value: "90", label: "Last 90 days" }]} />
        {everyone.data?.seesTeam && reps.length > 0 && (
          <Select value={rep} onValueChange={setRep}>
            <SelectTrigger className="h-8 w-auto min-w-[160px] rounded-none text-xs" aria-label="Rep"><SelectValue /></SelectTrigger>
            <SelectContent className="rounded-none">
              <SelectItem value="all">Everyone I can see</SelectItem>
              {reps.map((r) => <SelectItem key={r.userId} value={r.userId as string}>{r.name}</SelectItem>)}
            </SelectContent>
          </Select>
        )}
        {data.loading && <Loader2 className="size-4 animate-spin text-muted-foreground" aria-label="Loading" />}
        {page && !page.seesTeam && <span className="text-[11px] text-muted-foreground">Your own calls.</span>}
      </div>
      {data.error && <p role="alert" className="text-xs text-danger">{data.error}</p>}
      {page && page.totals.calls === 0 && (
        <EmptyState icon={PhoneCall} title="No calls in this period"
          description="Calls appear here from your call provider (Plugins → Telephony) and calls your team logs. Transcripts need call transcription switched on."
          action={can(session, "settings:manage") ? <Link href="/call-settings" className="text-xs text-accent hover:underline">Call transcription settings</Link> : undefined} />
      )}
      {page && page.totals.calls > 0 && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            <StatTile label="Calls" value={String(page.totals.calls)} detail={`since ${formatDate(page.since, { day: "numeric", month: "short" })}`} />
            <StatTile label="Connect rate" value={page.totals.connectRate === null ? "—" : `${page.totals.connectRate}%`} detail={`${page.totals.connected} connected`} />
            <StatTile label="Talk time" value={page.totals.talkSeconds === null ? "—" : hours(page.totals.talkSeconds)} detail={page.totals.talkSeconds === null ? "No call lengths recorded" : "Connected calls"} />
            <StatTile label="Average call" value={clock(page.totals.averageSeconds)} detail={page.totals.averageSeconds === null ? "No call lengths recorded" : "Connected calls with a length"} />
            <StatTile label="Transcribed" value={String(page.totals.analysed)} detail={page.totals.analysed ? "With insights" : "Switch on transcription"} />
          </div>

          <section className="border border-border bg-surface">
            <h2 className="border-b border-border px-4 py-2.5 text-sm font-semibold">By rep</h2>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[680px] text-xs">
                <thead className="text-left text-[11px] text-muted-foreground">
                  <tr className="border-b border-border">
                    <th className="px-4 py-2 font-medium">Rep</th><th className="px-3 py-2 text-right font-medium">Calls</th>
                    <th className="px-3 py-2 text-right font-medium">Connect rate</th><th className="px-3 py-2 text-right font-medium">Talk time</th>
                    <th className="px-3 py-2 text-right font-medium">Average</th><th className="px-3 py-2 text-right font-medium">Rep talks</th>
                    <th className="px-4 py-2 text-right font-medium">Questions / call</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {page.reps.map((r) => (
                    <tr key={r.userId ?? "none"}>
                      <td className="px-4 py-2 font-medium">{r.name}</td>
                      <td className="px-3 py-2 text-right tabular-nums">{r.calls}</td>
                      <td className="px-3 py-2 text-right tabular-nums">{r.connectRate === null ? "—" : `${r.connectRate}%`}</td>
                      <td className="px-3 py-2 text-right tabular-nums">{hours(r.talkSeconds)}</td>
                      <td className="px-3 py-2 text-right tabular-nums">{clock(r.averageSeconds)}</td>
                      <td className="px-3 py-2 text-right tabular-nums" title={`${r.analysed} transcribed call(s)`}>{r.agentTalkPercent === null ? "—" : `${r.agentTalkPercent}%`}</td>
                      <td className="px-4 py-2 text-right tabular-nums">{r.questionsPerCall ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="border-t border-border px-4 py-2 text-[11px] text-muted-foreground">&quot;Rep talks&quot; is the rep&apos;s share of the talking in transcribed calls; good discovery calls usually stay under 60%.</p>
          </section>

          <div className="grid gap-5 lg:grid-cols-2">
            <section className="border border-border bg-surface">
              <h2 className="border-b border-border px-4 py-2.5 text-sm font-semibold">By week</h2>
              <ul className="divide-y divide-border text-xs">
                {page.weeks.map((w) => (
                  <li key={w.week} className="grid grid-cols-[88px_minmax(0,1fr)_auto] items-center gap-3 px-4 py-2">
                    <span className="text-muted-foreground">{formatDate(w.week, { day: "numeric", month: "short" })}</span>
                    <span className="h-2 bg-surface-3" aria-hidden><span className="block h-2 bg-accent" style={{ width: `${(100 * w.calls) / maxWeek}%` }} /></span>
                    <span className="tabular-nums">{w.calls} {w.calls === 1 ? "call" : "calls"} · {w.connectRate === null ? "—" : `${w.connectRate}%`} connected</span>
                  </li>
                ))}
              </ul>
            </section>
            <section className="border border-border bg-surface">
              <h2 className="border-b border-border px-4 py-2.5 text-sm font-semibold">Trackers heard</h2>
              {page.trackers.length === 0 ? (
                <p className="px-4 py-3 text-xs text-muted-foreground">No tracker words heard in transcribed calls yet.{can(session, "settings:manage") && <> Add words like price, discount or a competitor&apos;s name in <Link href="/call-settings" className="text-accent hover:underline">call transcription settings</Link>.</>}</p>
              ) : (
                <ul className="flex flex-wrap gap-1.5 px-4 py-3">
                  {page.trackers.map((t) => (
                    <li key={t.name} className="border border-accent-border bg-accent-muted px-2 py-0.5 text-[11px] text-accent">{t.name} <span className="tabular-nums">×{t.count}</span></li>
                  ))}
                </ul>
              )}
              {moods > 0 && (
                <p className="border-t border-border px-4 py-2 text-[11px] text-muted-foreground">
                  Customer mood at the end of transcribed calls: {page.sentiment.positive} positive, {page.sentiment.neutral} neutral, {page.sentiment.negative} negative.
                </p>
              )}
            </section>
          </div>
        </>
      )}
    </div>
  );
}
