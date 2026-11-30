import type { LeadGrade, ScoreReason } from "@/lib/api/types";

/** The rules an admin edits (backend/janus_api/crm/scoring_rules.py `Rules`). */
export type WordsRule = { words: string[]; points: number };
export type CustomOp = "filled" | "is" | "contains" | "at_least" | "at_most";
export type ScoringRules = {
  fields: { phone: number; email: number; company: number; requirement: number };
  sources: { source: string; points: number }[];
  keywords: WordsRule[];
  locations: WordsRule[];
  customFields: { fieldId: string; op: CustomOp; value: string; points: number }[];
  stages: Partial<Record<"contacted" | "qualified", number>>;
  engagement: { signal: string; points: number; max: number }[];
  decay: { afterDays: number; fadeDays: number; appliesTo: "engagement" | "all" } | null;
  negatives: {
    spamWords: string[];
    spamPoints: number;
    jobSeekerWords: string[];
    jobSeekerPoints: number;
    competitorDomains: string[];
    competitorPoints: number;
    lostBeforePoints: number;
  };
};

export type Mode = "rules" | "learned" | "blend";

export type ModelSettings = {
  mode: Mode;
  blendLearned: number;
  hotAt: number;
  warmAt: number;
  rules: ScoringRules;
};

export type LearnedFactor = {
  key: string;
  label: string;
  direction: "up" | "down";
  weight: number;
  withRate: number | null;
  withoutRate: number | null;
  leads: number;
};

export type Learned = {
  status: "waiting" | "ready" | "not_enough" | "failed";
  won: number;
  lost: number;
  trainedAt: string | null;
  requested: boolean;
  minWon: number;
  minLost: number;
  metrics: {
    auc?: number | null;
    heldOut?: number;
    trainedOn?: number;
    baseRate?: number;
    bands?: { grade: LeadGrade; leads: number; winRate: number | null }[];
    factors?: LearnedFactor[];
  };
};

export type SavedVersion = {
  version: number;
  inherits: boolean;
  mode: Mode;
  blendLearned: number;
  hotAt: number;
  warmAt: number;
  note: string;
  savedBy: string;
  savedAt: string | null;
};

export type ScoringModel = {
  key: string;
  name: string;
  ownModel: boolean;
  current: ModelSettings & { version: number; method: Mode };
  saved: SavedVersion | null;
  learned: Learned | null;
};

export type Overview = {
  models: ScoringModel[];
  defaultRules: ScoringRules;
  signals: { key: string; label: string; learned: boolean }[];
  customFields: { id: string; name: string; on: "lead" | "customer"; type: string; options: string[] }[];
};

export type PreviewLead = {
  leadId: string;
  name: string;
  company: string;
  source: string;
  stage: string;
  currentScore: number | null;
  currentGrade: LeadGrade | null;
  score: number;
  grade: LeadGrade;
  rulesScore: number;
  learnedScore: number | null;
  reasons: ScoreReason[];
};

export type Preview = { method: Mode; learnedReady: boolean; leads: PreviewLead[] };
