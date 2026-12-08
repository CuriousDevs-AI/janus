/** Sales Analytics API shapes (/v1/crm/analytics/*). Money is rupees before GST, as strings. A role
 * that hides Deal value (field access) gets no money at all: those keys are left out (optional here). */

export type Compare = "previous" | "last_year" | "none";

export interface Period { start: string; end: string; days: number }
export interface Option { value: string; label: string }

export interface AnalyticsMeta {
  timezone: string;
  today: string;
  fiscalYearStart: string;
  people: Option[];
  showUnassigned: boolean;
  sources: Option[];
  definitions: Record<string, { label: string; definition: string }>;
  scope: "own" | "team" | "company";
}

export interface PeriodFigures {
  leadsIn: number;
  contactedFast: number;
  contactedFastPct: number | null;
  notContacted: number;
  /** Moved to Contacted or further with no call, chat or email by a person logged. */
  contactedUnlogged: number;
  dealsWon: number;
  wonValue?: string;
  dealsLost: number;
  leadsDropped: number;
  winRate: number | null;
  avgDeal?: string | null;
  cycleMedianDays: number | null;
  cycleMeanDays: number | null;
}

export interface AnalyticsSummary {
  period: Period;
  previous: Period | null;
  current: PeriodFigures;
  before: PeriodFigures | null;
  now: { openDeals: number; openValue?: string; weightedValue?: string; overdueActivities: number; overdueFollowUps: number; unassignedIncluded: boolean };
}

export interface FunnelStep { key: string; label: string; count: number; previous: number | null; pctOfLeads: number | null; pctOfPrevious: number | null }
export interface AnalyticsFunnel { period: Period; previous: Period | null; steps: FunnelStep[]; lost: number; lostPrevious: number | null }

/** inPipeline false: a stage the workspace's pipeline does not have (old data), weighted as zero. */
export interface StageLine { stage: string; label: string; deals: number; value?: string; weighted?: string; inPipeline: boolean }
export interface AnalyticsPipeline { stages: StageLine[]; slipped: number; undated: number; unassignedIncluded: boolean }

export interface SourceLine {
  source: string; label: string; leads: number; contactedFast: number; contactedFastPct: number | null;
  notContacted: number; qualified: number; qualifiedPct: number | null; deals: number; won: number;
  wonValue?: string; winPct: number | null; avgWon?: string | null; lost: number; open: number; revenue?: string;
}

export interface RepLine {
  ownerId: string | null; name: string; kind: "person" | "unassigned" | "median";
  leads: number; openLeads: number; notContacted: number; speedMedianMinutes: number | null;
  calls: number; connected: number; connectedPct: number | null; tasksDue: number; onTime: number;
  onTimePct: number | null; won: number; wonValue?: string; lost: number; winRate: number | null;
  openValue?: string; target?: string | null; attainmentPct?: number | null;
}
export interface AnalyticsReps { rows: RepLine[]; ownOnly: boolean; targetsShown: boolean }

export interface LossLine { category: string; label: string; deals: number; leads: number; count: number; value?: string; pctOfLost: number | null; stageAtLoss: string | null }

export interface ResponseFigures {
  leadsIn: number; touched: number; contactedFast: number; contactedFastPct: number | null; notContacted: number;
  speedMedianMinutes: number | null; speedP90Minutes: number | null; firstWaits: number;
  frtMedianMinutes: number | null; frtP90Minutes: number | null; waits: number; replied: number;
  replyMedianMinutes: number | null; replyP90Minutes: number | null; slaMeasured: number; slaMet: number;
  slaMetPct: number | null; missed: number; autoReplied: number;
}
export interface AgentLine { userId: string | null; name: string; waits: number; replied: number; frtMedianMinutes: number | null; replyMedianMinutes: number | null; slaMetPct: number | null; missed: number; waitingNow: number }
export interface HeatCell { weekday: number; hour: number; waits: number; medianMinutes: number | null }
export interface AnalyticsResponse {
  period: Period; previous: Period | null; current: ResponseFigures; before: ResponseFigures | null;
  waitingNow: number; oldestWaitMinutes: number | null; agents: AgentLine[]; heatmap: HeatCell[];
}

/** value is null for a share, average or median in a bucket with nothing to measure. */
export interface TrendPoint { bucket: string; value: string | null; previousBucket: string | null; previous: string | null }
export type TrendMetric = "leads" | "contacted_fast" | "won_deals" | "won_value" | "win_rate" | "avg_deal" | "cycle";
export interface AnalyticsTrend { metric: TrendMetric; bucket: "day" | "week" | "month"; points: TrendPoint[]; hidden?: boolean }

/** A plain sentence on what changed or needs attention; metric/bucket open its records. */
export interface AnalyticsHighlight { tone: "good" | "bad" | "info"; text: string; metric: string | null; bucket: string | null }

/** This calendar month so far against the bookings target, and what is due to close. */
export interface AnalyticsTarget {
  monthStart: string; monthEnd: string; today: string;
  won?: string; wonDeals: number;
  target?: string | null; targetOf: "person" | "people" | "workspace" | "company" | "";
  pctOfTarget?: number | null;
  daysTotal: number; daysGone: number;
  onTrack?: string | null; onTrackPct?: number | null;
  neededPerDay?: string | null;
  closingDeals: number; closingValue?: string; closingWeighted?: string;
}

export interface DrillRow { id: string; kind: "lead" | "deal" | "activity" | "chat"; title: string; detail: string; owner: string | null; at: string | null; stage: string | null; amount?: string | null; minutes: number | null; href: string }
export interface AnalyticsDrill { metric: string; bucket: string | null; kind: DrillRow["kind"]; total: number; rows: DrillRow[]; nextAfterId: string | null }
