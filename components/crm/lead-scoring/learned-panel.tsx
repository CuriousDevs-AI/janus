"use client";

import { ArrowDown, ArrowUp, RotateCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { formatDateTime } from "@/lib/format";
import { GRADE_LABELS } from "@/components/crm/leads/lead-score-badge";
import type { Learned } from "./types";

const pct = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${Math.round(v * 100)}%`);

function aucWords(auc: number) {
  if (auc >= 0.8) return "strong";
  if (auc >= 0.7) return "useful";
  if (auc >= 0.6) return "weak";
  return "barely better than chance";
}

/** The learned model, honestly: not enough history says how much there is. */
export function LearnedPanel({ learned, onRetrain, busy }: { learned: Learned; onRetrain: () => void; busy: boolean }) {
  const m = learned.metrics;
  return (
    <section className="border border-border bg-surface">
      <div className="flex flex-wrap items-start justify-between gap-2 border-b border-border px-4 py-2.5">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold">Learned from your won and lost leads</h3>
          <p className="text-[11px] text-muted-foreground">
            Fitted on the last 12 months, retrained every week.
            {learned.trainedAt ? ` Last trained ${formatDateTime(learned.trainedAt)}.` : " Not trained yet."}
          </p>
        </div>
        <Button size="sm" variant="secondary" onClick={onRetrain} disabled={busy || learned.requested}>
          <RotateCw className="size-3.5" />{learned.requested ? "Retraining soon" : "Retrain now"}
        </Button>
      </div>
      <div className="space-y-3 px-4 py-3 text-xs">
        {learned.status === "waiting" && <p className="text-muted-foreground">The worker trains it within about ten minutes of being asked.</p>}
        {learned.status === "failed" && <p className="text-danger">The last training failed. Retrain to try again; scores use your rules meanwhile.</p>}
        {learned.status === "not_enough" && (
          <p>
            <span className="font-semibold">Not enough history yet: {learned.won} won, {learned.lost} lost</span> in the last 12 months.
            {" "}It needs at least {learned.minWon} won and {learned.minLost} lost to learn anything you can trust. Until then, Learned and Blend score with your rules.
          </p>
        )}
        {learned.status === "ready" && (
          <>
            <div className="grid gap-2 sm:grid-cols-3">
              <div className="border border-border px-3 py-2">
                <p className="text-[11px] text-muted-foreground">History used</p>
                <p className="text-sm font-semibold tabular-nums">{learned.won} won · {learned.lost} lost</p>
              </div>
              <div className="border border-border px-3 py-2">
                <p className="text-[11px] text-muted-foreground">Accuracy (AUC) on {m.heldOut ?? 0} leads held back</p>
                <p className="text-sm font-semibold tabular-nums">{typeof m.auc === "number" ? `${m.auc.toFixed(2)} · ${aucWords(m.auc)}` : "Too few to measure"}</p>
              </div>
              <div className="border border-border px-3 py-2">
                <p className="text-[11px] text-muted-foreground">Won on average</p>
                <p className="text-sm font-semibold tabular-nums">{pct(m.baseRate)}</p>
              </div>
            </div>
            {m.bands && m.bands.length > 0 && (
              <div>
                <p className="mb-1 font-medium">Win rate by grade, on the leads held back</p>
                <div className="flex flex-wrap gap-2">
                  {m.bands.map((band) => (
                    <span key={band.grade} className="border border-border px-2 py-1 tabular-nums">
                      {GRADE_LABELS[band.grade]}: {pct(band.winRate)} <span className="text-muted-foreground">of {band.leads}</span>
                    </span>
                  ))}
                </div>
              </div>
            )}
            {m.factors && m.factors.length > 0 && (
              <div>
                <p className="mb-1 font-medium">What it learned matters most</p>
                <ul className="divide-y divide-border border border-border">
                  {m.factors.map((f) => (
                    <li key={f.key} className="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5">
                      <span className="flex min-w-0 items-center gap-1.5">
                        {f.direction === "up" ? <ArrowUp className="size-3.5 shrink-0 text-success" /> : <ArrowDown className="size-3.5 shrink-0 text-danger" />}
                        <span className="break-words">{f.label}</span>
                        <span className="text-muted-foreground">({f.direction === "up" ? "raises" : "lowers"} the chance, strength {Math.abs(f.weight).toFixed(2)})</span>
                      </span>
                      {f.withRate !== null && f.withoutRate !== null && (
                        <span className="tabular-nums text-muted-foreground">won {pct(f.withRate)} with it, {pct(f.withoutRate)} without</span>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <p className="text-[11px] text-muted-foreground">
              Closed leads had their whole history to gather calls and replies, so engagement may look a little stronger here than it is early on. Accepted quotes are left out: they are the win itself.
            </p>
          </>
        )}
      </div>
    </section>
  );
}
