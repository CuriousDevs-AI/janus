"use client";

import { useApi } from "@/lib/api/use-api";
import type {
  ActivityKindStats,
  AutomationAnalytics,
  CycleTrendPoint,
  DailyPoint,
  DashboardStats,
  FunnelData,
  RepData,
  RevenueTrendPoint,
  SourceBreakdown,
} from "@/lib/api/types";

export function useAnalytics(days = 30) {
  const stats = useApi<DashboardStats>("/dashboard/stats");
  const funnel = useApi<FunnelData[]>(`/dashboard/funnel?days=${days}`);
  const reps = useApi<RepData[]>(`/dashboard/reps?days=${days}`);
  const sources = useApi<SourceBreakdown[]>(`/dashboard/sources?days=${days}`);
  const daily = useApi<DailyPoint[]>(`/dashboard/daily?days=${days}`);
  const revenueTrend = useApi<RevenueTrendPoint[]>("/dashboard/revenue-trend?months=6");
  const cycleTrend = useApi<CycleTrendPoint[]>("/dashboard/cycle-trend?months=6");
  const activityStats = useApi<ActivityKindStats[]>(`/dashboard/activity-stats?days=${days}`);
  const automationAnalytics = useApi<AutomationAnalytics>("/business/automation-analytics");

  return { stats, funnel, reps, sources, daily, revenueTrend, cycleTrend, activityStats, automationAnalytics };
}
