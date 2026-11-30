"use client";

import Link from "next/link";
import { TrendingUp, BarChart3 } from "lucide-react";
import { cn } from "@/lib/utils";
import { LEAD_STAGES as stages, stageLabel as label } from "@/lib/lead-stages";
import { sourceMeta } from "@/lib/lead-sources";
import { SourceBadge } from "@/components/shared/source-badge";
import { formatNumber } from "@/lib/format";

/** /leads/summary: header counts over every lead in view, not one page. */
export interface LeadSummary {
  total: number; new: number; active: number; qualified: number; converted: number; lost: number;
  overdue: number; dueToday: number; dueSoon: number; unassigned: number;
  qualifyRate: number; conversionRate: number;
}

export function LeadQualityBar({ summary }: { summary: LeadSummary }) {
  const { conversionRate: conversion, overdue, new: stageNew, active, qualifyRate } = summary;

  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-6 py-2 text-[11px] text-muted-foreground">
      <span><span className="font-semibold tabular-nums text-foreground">{stageNew}</span> new</span>
      <span><span className="font-semibold tabular-nums text-foreground">{active}</span> active</span>
      <span><span className={cn("font-semibold tabular-nums", qualifyRate >= 30 ? "text-success" : "text-foreground")}>{qualifyRate}%</span> qualified</span>
      <span><span className={cn("font-semibold tabular-nums", conversion >= 25 ? "text-success" : conversion > 0 ? "text-warning" : "text-foreground")}>{conversion}%</span> conversion</span>
      {overdue > 0 && <span className="text-warning"><span className="font-semibold tabular-nums">{overdue}</span> overdue</span>}
    </div>
  );
}

/**
 * The quality of the whole pipeline in view, from the server's counts over every lead this person
 * may see (in the chosen CRM) — not the page on screen. Conversion by source is in Sales Analytics.
 */
export function LeadQualityAnalysis({
  summary,
  stageCounts,
  sourceCounts,
}: {
  summary?: LeadSummary;
  stageCounts?: Record<string, number>;
  sourceCounts?: Record<string, number>;
}) {
  if (!summary || !stageCounts || !sourceCounts) {
    return <div role="status" className="flex-1 p-6 text-sm text-muted-foreground">Counting your leads…</div>;
  }
  const { total, converted, lost, active, overdue, dueToday, unassigned, qualifyRate, conversionRate } = summary;
  const stageRows = stages.map((s) => ({ stage: s, count: stageCounts[s] ?? 0 }));
  const maxStage = Math.max(...stageRows.map((s) => s.count), 1);
  const sourceRows = Object.entries(sourceCounts).sort((a, b) => b[1] - a[1]);
  const n = (value: number) => formatNumber(value);

  return (
    <div className="flex-1 space-y-6 overflow-auto p-4 sm:p-6">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {([
          ["Active leads", n(active), `${n(converted)} converted · ${n(lost)} lost`, conversionRate >= 25 ? "bg-success" : "bg-warning"],
          ["Conversion rate", `${conversionRate}%`, `${n(converted)} of ${n(total)} leads became deals`, conversionRate >= 30 ? "bg-success" : conversionRate >= 15 ? "bg-warning" : "bg-danger"],
          ["Qualified", `${qualifyRate}%`, "of all leads reached Qualified or further", qualifyRate >= 40 ? "bg-success" : qualifyRate >= 20 ? "bg-warning" : "bg-danger"],
          ["Follow-ups late", n(overdue), `${n(dueToday)} more due today`, overdue === 0 ? "bg-success" : "bg-danger"],
        ] as const).map(([title, value, detail, dot]) => (
          <div key={title} className="border border-border bg-surface p-4">
            <div className="flex items-center gap-1.5"><span className={cn("size-2 rounded-full", dot)} /><span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{title}</span></div>
            <div className="mt-1.5 text-2xl font-bold tabular-nums">{value}</div>
            <span className="text-[11px] text-muted-foreground">{detail}</span>
          </div>
        ))}
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <div className="border border-border bg-surface p-4">
          <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold"><TrendingUp className="size-4 text-accent" /> Leads by stage</h3>
          <div className="space-y-2">
            {stageRows.map(({ stage: s, count }) => (
              <div key={s} className="flex items-center gap-3">
                <span className="w-24 truncate text-xs text-muted-foreground">{label(s)}</span>
                <div className="h-5 flex-1 overflow-hidden bg-surface-2">
                  <div className={cn("h-full transition-all", s === "converted" ? "bg-success" : s === "lost" ? "bg-danger" : s === "new" ? "bg-accent" : "bg-accent/60")} style={{ width: `${(count / maxStage) * 100}%` }} />
                </div>
                <span className="w-12 text-right text-xs font-semibold tabular-nums">{n(count)}</span>
                <span className="w-10 text-right text-[10px] text-muted-foreground">{total > 0 ? Math.round((count / total) * 100) : 0}%</span>
              </div>
            ))}
          </div>
        </div>

        <div className="border border-border bg-surface p-4">
          <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold"><BarChart3 className="size-4 text-accent" /> Leads by source</h3>
          {sourceRows.length === 0 ? <p className="text-xs text-muted-foreground">No leads yet.</p> : (
            <div className="space-y-2.5">
              {sourceRows.slice(0, 10).map(([src, count]) => (
                <div key={src} className="flex items-center gap-3">
                  <SourceBadge source={src} className="w-28 shrink-0" />
                  <div className="h-5 flex-1 overflow-hidden bg-surface-2">
                    <div className={cn("h-full", sourceMeta(src).bg.replace("/10", "/40"))} style={{ width: `${(count / Math.max(sourceRows[0][1], 1)) * 100}%` }} />
                  </div>
                  <span className="w-12 text-right text-xs font-semibold tabular-nums">{n(count)}</span>
                </div>
              ))}
            </div>
          )}
          <Link href="/analytics?workspace=crm-sales" className="mt-3 inline-block text-xs font-medium text-accent hover:underline">Conversion by source is in Sales Analytics</Link>
        </div>
      </div>

      {unassigned > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 border border-warning/30 bg-warning/5 px-4 py-3 text-xs">
          <span className="font-medium text-warning">{n(unassigned)} lead{unassigned !== 1 ? "s have" : " has"} nobody following up.</span>
          <Link href="/leads?owner=none&workspace=crm-sales" className="font-medium text-accent hover:underline">Show them</Link>
        </div>
      )}
    </div>
  );
}
