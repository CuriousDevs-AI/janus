"use client";

import { useState } from "react";
import { ChevronLeft, ChevronRight, Target, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import Link from "next/link";
import type { ForecastBucket, ForecastData, RepAttainment, SalesTarget } from "@/lib/api/types";
import { PageHeader } from "@/components/shared/page-header";
import { MetricCard } from "@/components/shared/metric-card";
import { formatCurrencyINR } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatDate } from "@/lib/format";
import { useFieldAccess } from "@/lib/crm/field-access";

const HIDDEN_FOR_ROLE = "Hidden for your role";

/** Open deals that sit outside this month's forecast, largest first, each opening the deal. A role
 * that hides deal value gets them by close date, with no amounts (the server sends none). */
function DealBucket({ title, hint, bucket, valueHidden }: { title: string; hint: string; bucket: ForecastBucket; valueHidden: boolean }) {
  if (!bucket.count) return null;
  return <section className="rounded-lg border border-border bg-surface">
    <header className="border-b border-border px-4 py-3">
      <h3 className="flex items-baseline justify-between gap-2 text-sm font-semibold">{title}<span className="text-xs font-normal tabular-nums text-muted-foreground">{bucket.count} {bucket.count === 1 ? "deal" : "deals"}{valueHidden ? "" : ` · ${formatCurrencyINR(Number(bucket.value))}`}</span></h3>
      <p className="mt-0.5 text-xs text-muted-foreground">{hint}</p>
    </header>
    <ul className="divide-y divide-border">{bucket.deals.map((deal) => <li key={deal.id}>
      <Link href={`/deals/${deal.id}`} className="grid gap-x-3 px-4 py-2 text-sm hover:bg-surface-2 sm:grid-cols-[minmax(0,1fr)_auto]">
        <span className="min-w-0 truncate font-medium">{deal.name}</span>
        {!valueHidden && <span className="tabular-nums text-muted-foreground">{formatCurrencyINR(Number(deal.amount))}</span>}
        <span className="truncate text-xs text-muted-foreground sm:col-span-2">{[deal.stage, deal.owner, deal.expectedCloseAt ? `was due ${formatDate(deal.expectedCloseAt, { day: "numeric", month: "short" })}` : null].filter(Boolean).join(" · ")}</span>
      </Link>
    </li>)}</ul>
    {bucket.count > bucket.deals.length && <p className="border-t border-border px-4 py-2 text-xs text-muted-foreground">And {bucket.count - bucket.deals.length} more on the Deals page.</p>}
  </section>;
}

function periodLabel(p: string) {
  const [y, m] = p.split("-");
  return formatDate(`${y}-${m.padStart(2, "0")}-01`, { month: "long", year: "numeric" });
}

function currentPeriod() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}

function shiftPeriod(p: string, delta: number) {
  const [y, m] = p.split("-").map(Number);
  const d = new Date(y, m - 1 + delta, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

// Where the month's target comes from, as the server found it.
const TARGET_OF: Record<string, string | undefined> = {
  person: "Personal goal",
  workspace: "Workspace goal",
  company: "Company goal",
  people: "Sum of people's goals",
};

export default function ForecastPage() {
  const session = useSession();
  // Setting a target is for people who manage goals; the server checks the same permission.
  const canManage = can(session, "goals:manage");
  const [period, setPeriod] = useState(currentPeriod);
  const [setTargetOpen, setSetTargetOpen] = useState(false);
  const [targetAmount, setTargetAmount] = useState("");
  // Whose target: the company's is for owners and admins (who see everyone); a manager sets his
  // team's people one by one. The server checks the same.
  const companyWide = can(session, "leads:read_all");
  const [targetFor, setTargetFor] = useState<string>("");
  const [busy, setBusy] = useState(false);

  // A role that hides deal value gets counts only: the server leaves every amount and total out.
  const valueHidden = useFieldAccess().hidden("amount");
  const forecast = useApi<ForecastData>(`/forecast?period=${period}`);
  const reps = useApi<RepAttainment[]>(`/forecast/reps?period=${period}`);
  const targets = useApi<SalesTarget[]>(`/targets?period=${period}`);

  const f = forecast.data;
  const targetVal = Number(f?.targetAmount ?? 0);
  const wonVal = Number(f?.wonToDate ?? 0);
  const pipelineVal = Number(f?.weightedPipeline ?? 0);
  const attainPct = targetVal > 0 ? Math.round((wonVal / targetVal) * 100) : 0;

  const people = reps.data ?? [];
  const chosenFor = targetFor || (companyWide ? "company" : people[0]?.ownerId ?? "");

  async function saveTarget() {
    if (!chosenFor) { toast.error("Choose whose target this is"); return; }
    if (!targetAmount.trim()) { toast.error("Enter a target amount"); return; }
    setBusy(true);
    try {
      await api("/targets", {
        method: "POST",
        body: JSON.stringify({ period, targetAmount: targetAmount.trim(), ownerId: chosenFor === "company" ? null : chosenFor }),
      });
      toast.success("Target saved");
      setSetTargetOpen(false);
      setTargetAmount("");
      forecast.reload();
      targets.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Sales Forecast"
        description={`Pipeline forecast for ${periodLabel(period)}`}
        actions={
          <div className="flex items-center gap-2">
            <Button size="sm" variant="secondary" aria-label="Refresh" onClick={() => { forecast.reload(); reps.reload(); targets.reload(); }}>
              <RefreshCw className="size-3.5" />
            </Button>
            {canManage && (
              <Button size="sm" onClick={() => setSetTargetOpen(true)}>
                <Target className="size-3.5" /> Set Target
              </Button>
            )}
          </div>
        }
      />

      <div className="flex items-center justify-center gap-4 border-b border-border px-6 pb-4">
        <Button size="sm" variant="ghost" aria-label="Previous period" onClick={() => setPeriod(shiftPeriod(period, -1))}>
          <ChevronLeft className="size-4" />
        </Button>
        <span className="text-sm font-semibold">{periodLabel(period)}</span>
        <Button size="sm" variant="ghost" aria-label="Next period" onClick={() => setPeriod(shiftPeriod(period, 1))}>
          <ChevronRight className="size-4" />
        </Button>
      </div>

      {forecast.error && (
        <p role="alert" className="mx-6 mt-3 rounded-lg border border-danger/30 bg-danger/10 px-4 py-2.5 text-sm text-danger">
          {forecast.error}
        </p>
      )}

      <div className="flex-1 overflow-auto px-6 py-5 space-y-6">
        {valueHidden ? (
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <MetricCard label="Closing this month" value={String((f?.stageBreakdown ?? []).reduce((n, s) => n + s.count, 0))} delta="Open deals expected to close" />
            <MetricCard label="Slipped" value={String(f?.slipped.count ?? 0)} delta="Close date already passed" />
            <MetricCard label="No close date" value={String(f?.undated.count ?? 0)} delta="In no month's forecast" />
            <MetricCard label="Target, won and pipeline" value={HIDDEN_FOR_ROLE} delta="Your role does not include deal value" />
          </div>
        ) : <div className="grid grid-cols-2 gap-3 lg:grid-cols-3 xl:grid-cols-6">
          <MetricCard label="Target" value={targetVal > 0 ? formatCurrencyINR(targetVal) : "Not set"} delta={targetVal > 0 ? TARGET_OF[f?.targetOf ?? ""] : undefined} />
          <MetricCard label="Won to date" value={formatCurrencyINR(wonVal)} delta={targetVal > 0 ? `${attainPct}% of target` : undefined} />
          <MetricCard label="Commit" value={formatCurrencyINR(Number(f?.commit ?? 0))} delta="Won + deals in Commit, marked or by their stage" />
          <MetricCard label="Best case" value={formatCurrencyINR(Number(f?.bestCase ?? 0))} delta="Commit + deals marked Best case" />
          <MetricCard label="Weighted pipeline" value={formatCurrencyINR(pipelineVal)} delta="Closing this month × stage chance" />
          <MetricCard label="Gap to target" value={targetVal <= 0 ? "—" : Number(f?.gap ?? 0) <= 0 ? "On track" : formatCurrencyINR(Number(f?.gap ?? 0))}
            delta={targetVal > 0 && Number(f?.gap ?? 0) > 0 && pipelineVal > 0 ? `Pipeline covers ${Math.round((pipelineVal / Number(f?.gap)) * 100)}%` : undefined} />
        </div>}

        {f && (f.slipped.count > 0 || f.undated.count > 0) && <div className="grid gap-4 lg:grid-cols-2">
          <DealBucket title="Slipped" hint="Open deals whose close date has passed. Give each a new date, or mark it lost." bucket={f.slipped} valueHidden={valueHidden} />
          <DealBucket title="No close date" hint="Open deals in no month's forecast until they get a close date." bucket={f.undated} valueHidden={valueHidden} />
        </div>}

        {targetVal > 0 && !valueHidden && (
          <div className="rounded-lg border border-border bg-surface p-4">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Target Progress</h3>
            <div className="mt-3 h-6 overflow-hidden rounded-full bg-surface-3">
              <div
                className="flex h-full items-center rounded-full"
                style={{ width: `${Math.min(100, attainPct + (pipelineVal / targetVal * 100))}%` }}
              >
                <div
                  className="h-full rounded-l-full bg-success"
                  style={{ width: `${Math.min(100, attainPct / (attainPct + pipelineVal / targetVal * 100) * 100)}%` }}
                />
                <div className="h-full flex-1 bg-accent/40" />
              </div>
            </div>
            <div className="mt-2 flex justify-between text-[10px] text-muted-foreground">
              <span>Won: {formatCurrencyINR(wonVal)}</span>
              <span>Weighted pipeline: {formatCurrencyINR(pipelineVal)}</span>
              <span>Gap: {formatCurrencyINR(Number(f?.gap ?? 0))}</span>
            </div>
          </div>
        )}


        <p className="text-xs text-muted-foreground md:hidden">Swipe the table sideways to see more columns.</p>
        <section className="rounded-lg border border-border bg-surface">
          <div className="border-b border-border px-4 py-3">
            <h3 className="text-[13px] font-semibold">Pipeline by stage: deals expected to close in {periodLabel(period)}</h3>
          </div>
          <div className="overflow-x-auto">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Stage</TableHead>
                <TableHead className="text-right">Deals</TableHead>
                {!valueHidden && <TableHead className="text-right">Value</TableHead>}
                <TableHead className="text-right">Weight</TableHead>
                {valueHidden ? <TableHead className="text-right">Value</TableHead> : <>
                  <TableHead className="text-right">Weighted Value</TableHead>
                  <TableHead className="hidden sm:table-cell">Distribution</TableHead>
                </>}
              </TableRow>
            </TableHeader>
            <TableBody>
              {(() => {
                // Only the stages the forecast returned; no invented rows or weights.
                const breakdown = f?.stageBreakdown ?? [];
                if (!breakdown.length) return <TableRow><TableCell colSpan={6} className="py-6 text-center text-sm text-muted-foreground">No open deals are expected to close in this month.</TableCell></TableRow>;
                const maxVal = Math.max(...breakdown.map((s) => Number(s.value)), 1);
                return breakdown.map((s) => (
                  <TableRow key={s.stage}>
                    <TableCell className="capitalize font-medium">{s.stage}</TableCell>
                    <TableCell className="text-right">{s.count}</TableCell>
                    {!valueHidden && <TableCell className="text-right">{formatCurrencyINR(Number(s.value))}</TableCell>}
                    <TableCell className="text-right">{s.weight}%</TableCell>
                    {valueHidden ? <TableCell className="text-right text-xs text-muted-foreground">{HIDDEN_FOR_ROLE}</TableCell> : <><TableCell className="text-right font-semibold">{formatCurrencyINR(Number(s.weightedValue))}</TableCell>
                    <TableCell className="hidden sm:table-cell">
                      <div className="h-2 w-24 overflow-hidden rounded-full bg-surface-3">
                        <div className="h-full rounded-full bg-accent/60" style={{ width: `${(Number(s.value) / maxVal) * 100}%` }} />
                      </div>
                    </TableCell></>}
                  </TableRow>
                ));
              })()}
            </TableBody>
          </Table>
          </div>
        </section>

        <section className="rounded-lg border border-border bg-surface">
          <div className="border-b border-border px-4 py-3">
            <h3 className="text-[13px] font-semibold">Rep Attainment</h3>
          </div>
          {(reps.data ?? []).length === 0 ? (
            <p className="px-4 py-6 text-sm text-muted-foreground">No rep data for this period.</p>
          ) : valueHidden ? (
            <p className="px-4 py-6 text-sm text-muted-foreground">{HIDDEN_FOR_ROLE}: targets, won value and attainment are worked out from deal value, which your role does not include. Sales Analytics shows each person&apos;s deals won and win rate.</p>
          ) : (
            <div className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Rep</TableHead>
                  <TableHead className="text-right">Target</TableHead>
                  <TableHead className="text-right">Won</TableHead>
                  <TableHead className="text-right">Weighted pipeline</TableHead>
                  <TableHead className="text-right">Attainment</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(reps.data ?? []).map((r) => (
                  <TableRow key={r.ownerId} className="hover:bg-surface-2">
                    <TableCell className="font-medium">{r.name}</TableCell>
                    <TableCell className="text-right">{r.attainmentPct === null ? "—" : formatCurrencyINR(Number(r.targetAmount))}</TableCell>
                    <TableCell className="text-right">{formatCurrencyINR(Number(r.wonAmount))}</TableCell>
                    <TableCell className="text-right">{formatCurrencyINR(Number(r.weightedPipeline))}</TableCell>
                    <TableCell className="text-right">
                      {r.attainmentPct === null ? <Badge variant="neutral">No target</Badge> : <div className="flex items-center justify-end gap-2">
                        <div className="hidden w-20 sm:block">
                          <div className="h-2 overflow-hidden rounded-full bg-surface-3">
                            <div
                              className={`h-full rounded-full ${Number(r.attainmentPct) >= 100 ? "bg-success" : Number(r.attainmentPct) >= 50 ? "bg-accent" : "bg-amber-500"}`}
                              style={{ width: `${Math.min(100, Number(r.attainmentPct))}%` }}
                            />
                          </div>
                        </div>
                        <Badge variant={Number(r.attainmentPct) >= 100 ? "success" : Number(r.attainmentPct) >= 50 ? "accent" : "neutral"}>
                          {r.attainmentPct}%
                        </Badge>
                      </div>}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            </div>
          )}
        </section>
      </div>

      <Dialog open={setTargetOpen} onOpenChange={setSetTargetOpen}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>Set Sales Target — {periodLabel(period)}</DialogTitle>
          </DialogHeader>
          <div>
            <Label htmlFor="target-for">For</Label>
            <select id="target-for" className="mt-1 h-9 w-full border border-input bg-surface-2 px-2.5 text-sm" value={chosenFor} onChange={(e) => setTargetFor(e.target.value)}>
              {companyWide && <option value="company">The whole company</option>}
              {people.map((p) => <option key={p.ownerId} value={p.ownerId}>{p.name}</option>)}
            </select>
            {!companyWide && <p className="mt-1 text-xs text-muted-foreground">You set targets for the people in your team; the company target is set by an owner or admin.</p>}
          </div>
          <div>
            <Label>Target Amount (INR)</Label>
            <Input
              type="number"
              value={targetAmount}
              onChange={(e) => setTargetAmount(e.target.value)}
              placeholder="e.g. 5000000"
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setSetTargetOpen(false)}>Cancel</Button>
            <Button onClick={saveTarget} disabled={busy}>{busy ? "Saving..." : "Save"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
