"use client";

import { useState } from "react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useApi } from "@/lib/api/use-api";
import type { LeadGrade, LeadScore, ScoreReason } from "@/lib/api/types";
import { cn } from "@/lib/utils";

export const GRADE_LABELS: Record<LeadGrade, string> = { hot: "Hot", warm: "Warm", cold: "Cold" };

const GRADE_TONE: Record<LeadGrade, { dot: string; text: string; badge: string }> = {
  hot: { dot: "bg-danger", text: "text-danger", badge: "border-danger/30 bg-danger-muted text-danger" },
  warm: { dot: "bg-warning", text: "text-warning", badge: "border-warning/30 bg-warning-muted text-warning" },
  cold: { dot: "bg-info", text: "text-info", badge: "border-info/30 bg-info-muted text-info" },
};

const METHOD_WORDS: Record<LeadScore["method"], string> = {
  rules: "Scored by your rules",
  learned: "Scored by the model learned from your won and lost leads",
  blend: "Scored by your rules blended with the learned model",
};

function points(value: number) {
  const rounded = Math.round(value * 10) / 10;
  return `${rounded > 0 ? "+" : rounded < 0 ? "−" : ""}${Math.abs(rounded)}`;
}

/** "Why this score": the three biggest pushes up or down, largest first. With every factor
 * (`factors`, as stored with the score) the rest are added up on one line, so the points shown
 * account for all of them. */
export function ScoreReasons({ reasons, factors, className }: { reasons: ScoreReason[]; factors?: Record<string, number>; className?: string }) {
  if (!reasons.length) return <p className={cn("text-xs text-muted-foreground", className)}>Nothing about this lead adds or takes points yet.</p>;
  const shown = new Set(reasons.map((reason) => reason.key));
  const others = Object.entries(factors ?? {}).filter(([key, value]) => !shown.has(key) && value !== 0);
  const rest = others.reduce((sum, [, value]) => sum + value, 0);
  const rows = others.length ? [...reasons, { key: "_rest", label: `${others.length} more ${others.length === 1 ? "signal" : "signals"}`, points: rest }] : reasons;
  return (
    <ul className={cn("space-y-1", className)}>
      {rows.map((reason) => (
        <li key={reason.key} className="flex items-baseline justify-between gap-3 text-xs">
          <span className={cn("min-w-0 break-words", reason.key === "_rest" ? "text-muted-foreground" : "text-foreground")}>{reason.label}</span>
          <span className={cn("shrink-0 font-semibold tabular-nums", reason.points > 0 ? "text-success" : reason.points < 0 ? "text-danger" : "text-muted-foreground")}>{points(reason.points)}</span>
        </li>
      ))}
    </ul>
  );
}

function ScoreDetail({ leadId, known }: { leadId: string; known?: LeadScore }) {
  const fetched = useApi<LeadScore>(known ? null : `/leads/${leadId}/score`);
  const data = known ?? fetched.data;
  if (!data) return <p className="text-xs text-muted-foreground">{fetched.error ? `The score could not be read: ${fetched.error}` : "Reading the score…"}</p>;
  return (
    <div className="space-y-2.5">
      <div className="flex items-baseline justify-between gap-2">
        <p className="text-sm font-semibold">Lead score {data.score}<span className="font-normal text-muted-foreground"> / 100</span></p>
        {data.grade && <span className={cn("text-xs font-semibold", GRADE_TONE[data.grade].text)}>{GRADE_LABELS[data.grade]}</span>}
      </div>
      <div>
        <p className="mb-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Why this score</p>
        <ScoreReasons reasons={data.reasons} factors={data.factors} />
      </div>
      <p className="border-t border-border pt-2 text-[11px] text-muted-foreground">
        {METHOD_WORDS[data.method]}{data.method === "blend" && data.rulesScore !== null && data.learnedScore !== null ? ` (rules ${data.rulesScore}, learned ${data.learnedScore})` : ""}.
      </p>
    </div>
  );
}

/**
 * A lead's score and grade. With `score` and `grade` from the list it reads nothing until opened;
 * opening it shows why. `detail` (the lead page's own GET /score) is shown as it is.
 */
export function LeadScoreBadge({
  leadId,
  score,
  grade,
  detail,
  variant = "inline",
}: {
  leadId: string;
  score?: number | null;
  grade?: LeadGrade | null;
  detail?: LeadScore;
  variant?: "inline" | "badge";
}) {
  const [open, setOpen] = useState(false);
  const value = detail?.score ?? score;
  const shownGrade = detail?.grade ?? grade ?? null;
  if (value === undefined || value === null) return <span className="text-xs text-muted-foreground" title="Not scored yet">—</span>;
  const tone = shownGrade ? GRADE_TONE[shownGrade] : null;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          onClick={(event) => event.stopPropagation()}
          title="Why this score"
          className={cn(
            "inline-flex items-center gap-1 text-xs font-semibold tabular-nums",
            variant === "badge" ? cn("border px-1.5 py-0.5 text-[10px]", tone?.badge ?? "border-border bg-surface-3 text-muted-foreground") : tone?.text ?? "text-muted-foreground",
          )}
        >
          {variant === "inline" && <span className={cn("size-1.5", tone?.dot ?? "bg-muted-foreground")} />}
          {shownGrade ? `${GRADE_LABELS[shownGrade]} · ${value}` : `Score ${value}`}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-72 bg-surface p-3" onClick={(event) => event.stopPropagation()}>
        {open && <ScoreDetail leadId={leadId} known={detail} />}
      </PopoverContent>
    </Popover>
  );
}
