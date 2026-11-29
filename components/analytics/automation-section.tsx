"use client";

import { MetricCard } from "@/components/shared/metric-card";
import { useApi } from "@/lib/api/use-api";
import { formatNumber } from "@/lib/utils";

/** What GET /business/automation-analytics counts: real runs only (tests are not runs). */
type AutomationFigures = { total: number; completed: number; failed: number; waiting: number; pendingApproval: number; successRate: string | null; days: number };

/** Workflow runs in the last 30 days, counted on the server. */
export function AutomationSection() {
  const figures = useApi<AutomationFigures>("/business/automation-analytics?days=30");
  if (figures.error) return <p className="text-sm text-muted-foreground">Workflow figures are not available: {figures.error}</p>;
  const data = figures.data;
  const dash = figures.loading && !data ? "…" : null;
  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
      <MetricCard label="Runs (30d)" value={dash ?? formatNumber(data?.total ?? 0)} />
      <MetricCard label="Success rate" value={dash ?? (data?.successRate ? `${data.successRate}%` : "No finished runs")} />
      <MetricCard label="Failed runs (30d)" value={dash ?? String(data?.failed ?? 0)} />
      <MetricCard label="Waiting for approval" value={dash ?? String(data?.pendingApproval ?? 0)} />
    </div>
  );
}
