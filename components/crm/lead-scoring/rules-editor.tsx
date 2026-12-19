"use client";

import { useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { LEAD_SOURCES, sourceLabel } from "@/lib/crm/lead-sources";
import { cn } from "@/lib/utils";
import type { CustomOp, Overview, ScoringRules, WordsRule } from "./types";

const selectClass = "h-8 border border-border bg-surface px-2 text-xs text-foreground";

function words(raw: string) {
  return raw.split(",").map((w) => w.trim()).filter(Boolean);
}

/** Points box: whole numbers, kept within what the server accepts. */
export function PointsInput({ value, onChange, min = -100, max = 100, label, className }: { value: number; onChange: (v: number) => void; min?: number; max?: number; label: string; className?: string }) {
  return (
    <Input
      type="number"
      inputMode="numeric"
      aria-label={label}
      min={min}
      max={max}
      value={Number.isFinite(value) ? value : 0}
      onChange={(e) => {
        const n = Math.round(Number(e.target.value));
        onChange(Number.isFinite(n) ? Math.max(min, Math.min(max, n)) : 0);
      }}
      className={cn("h-8 w-20 text-right text-xs tabular-nums", className)}
    />
  );
}

/** Comma-separated words, kept as typed so a trailing comma does not vanish. */
function WordsInput({ value, onChange, placeholder, label }: { value: string[]; onChange: (v: string[]) => void; placeholder: string; label: string }) {
  const [raw, setRaw] = useState(value.join(", "));
  return <Input aria-label={label} value={raw} placeholder={placeholder} onChange={(e) => { setRaw(e.target.value); onChange(words(e.target.value)); }} className="h-8 min-w-0 flex-1 text-xs" />;
}

function Section({ title, hint, children, action }: { title: string; hint: string; children: React.ReactNode; action?: React.ReactNode }) {
  return (
    <section className="border border-border bg-surface">
      <div className="flex flex-wrap items-start justify-between gap-2 border-b border-border px-4 py-2.5">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold">{title}</h3>
          <p className="text-[11px] text-muted-foreground">{hint}</p>
        </div>
        {action}
      </div>
      <div className="space-y-2 px-4 py-3">{children}</div>
    </section>
  );
}

function Row({ children }: { children: React.ReactNode }) {
  return <div className="flex flex-wrap items-center gap-2">{children}</div>;
}

function Remove({ onClick, label }: { onClick: () => void; label: string }) {
  return <button type="button" onClick={onClick} aria-label={label} className="p-1 text-muted-foreground hover:text-danger"><Trash2 className="size-3.5" /></button>;
}

function AddButton({ onClick, children }: { onClick: () => void; children: React.ReactNode }) {
  return <Button type="button" size="sm" variant="secondary" onClick={onClick}><Plus className="size-3.5" />{children}</Button>;
}

function WordRules({ rules, onChange, placeholder, noun }: { rules: WordsRule[]; onChange: (r: WordsRule[]) => void; placeholder: string; noun: string }) {
  return (
    <>
      {rules.length === 0 && <p className="text-xs text-muted-foreground">No {noun} rules yet.</p>}
      {rules.map((rule, i) => (
        <Row key={i}>
          <WordsInput label={`${noun} words ${i + 1}`} value={rule.words} placeholder={placeholder} onChange={(w) => onChange(rules.map((r, j) => (j === i ? { ...r, words: w } : r)))} />
          <PointsInput label={`${noun} points ${i + 1}`} value={rule.points} onChange={(p) => onChange(rules.map((r, j) => (j === i ? { ...r, points: p } : r)))} />
          <Remove label={`Remove ${noun} rule ${i + 1}`} onClick={() => onChange(rules.filter((_, j) => j !== i))} />
        </Row>
      ))}
    </>
  );
}

const OPS: { value: CustomOp; label: string }[] = [
  { value: "is", label: "is" },
  { value: "contains", label: "contains" },
  { value: "at_least", label: "is at least" },
  { value: "at_most", label: "is at most" },
  { value: "filled", label: "is filled in" },
];

export function RulesEditor({ rules, onChange, overview }: { rules: ScoringRules; onChange: (r: ScoringRules) => void; overview: Overview }) {
  const set = <K extends keyof ScoringRules>(key: K, value: ScoringRules[K]) => onChange({ ...rules, [key]: value });
  const engagement = new Map(rules.engagement.map((e) => [e.signal, e]));
  const setSignal = (signal: string, points: number, max: number) => {
    const others = rules.engagement.filter((e) => e.signal !== signal);
    set("engagement", points === 0 ? others : [...others, { signal, points, max: Math.max(0, max) }]);
  };
  const usedSources = new Set(rules.sources.map((s) => s.source));
  const neg = rules.negatives;
  const setNeg = (patch: Partial<ScoringRules["negatives"]>) => set("negatives", { ...neg, ...patch });

  return (
    <div className="space-y-3">
      <Section title="Details they gave" hint="Points when the lead has each of these.">
        <div className="grid gap-2 sm:grid-cols-2">
          {([["phone", "Phone number"], ["email", "Email address"], ["company", "Company name"], ["requirement", "Wrote what they need (10+ characters)"]] as const).map(([key, label]) => (
            <label key={key} className="flex items-center justify-between gap-2 text-xs">
              <span>{label}</span>
              <PointsInput label={label} value={rules.fields[key]} onChange={(p) => set("fields", { ...rules.fields, [key]: p })} />
            </label>
          ))}
        </div>
      </Section>

      <Section
        title="Where it came from"
        hint="Points by lead source, such as IndiaMART or your website."
        action={<AddButton onClick={() => { const next = LEAD_SOURCES.find((s) => !usedSources.has(s)); if (next) set("sources", [...rules.sources, { source: next, points: 5 }]); }}>Add source</AddButton>}
      >
        {rules.sources.length === 0 && <p className="text-xs text-muted-foreground">No source gets points.</p>}
        {rules.sources.map((rule, i) => (
          <Row key={i}>
            <select aria-label={`Source ${i + 1}`} value={rule.source} onChange={(e) => set("sources", rules.sources.map((r, j) => (j === i ? { ...r, source: e.target.value } : r)))} className={cn(selectClass, "min-w-40 flex-1")}>
              {LEAD_SOURCES.filter((s) => s === rule.source || !usedSources.has(s)).map((s) => <option key={s} value={s}>{sourceLabel(s)}</option>)}
            </select>
            <PointsInput label={`Source points ${i + 1}`} value={rule.points} onChange={(p) => set("sources", rules.sources.map((r, j) => (j === i ? { ...r, points: p } : r)))} />
            <Remove label={`Remove source ${i + 1}`} onClick={() => set("sources", rules.sources.filter((_, j) => j !== i))} />
          </Row>
        ))}
      </Section>

      <Section title="Words in what they need" hint="Points when the requirement mentions any of the words (whole words, any case)." action={<AddButton onClick={() => set("keywords", [...rules.keywords, { words: [], points: 10 }])}>Add words</AddButton>}>
        <WordRules rules={rules.keywords} onChange={(r) => set("keywords", r)} placeholder="bulk, wholesale, monthly order" noun="Requirement" />
      </Section>

      <Section title="Place" hint="Points by the customer's state (place of supply on the customer or its company). For a city, use a custom field below." action={<AddButton onClick={() => set("locations", [...rules.locations, { words: [], points: 5 }])}>Add place</AddButton>}>
        <WordRules rules={rules.locations} onChange={(r) => set("locations", r)} placeholder="Maharashtra, Gujarat" noun="Place" />
      </Section>

      <Section
        title="Custom fields"
        hint="Points from your own lead or customer fields."
        action={overview.customFields.length > 0 ? <AddButton onClick={() => set("customFields", [...rules.customFields, { fieldId: overview.customFields[0].id, op: "is", value: "", points: 5 }])}>Add field rule</AddButton> : undefined}
      >
        {overview.customFields.length === 0 && <p className="text-xs text-muted-foreground">No custom fields on leads or customers yet. Add them in CRM Management → Custom Fields.</p>}
        {rules.customFields.map((rule, i) => {
          const field = overview.customFields.find((f) => f.id === rule.fieldId);
          const update = (patch: Partial<typeof rule>) => set("customFields", rules.customFields.map((r, j) => (j === i ? { ...r, ...patch } : r)));
          return (
            <Row key={i}>
              <select aria-label={`Custom field ${i + 1}`} value={rule.fieldId} onChange={(e) => update({ fieldId: e.target.value })} className={cn(selectClass, "min-w-36")}>
                {!field && <option value={rule.fieldId}>A removed field</option>}
                {overview.customFields.map((f) => <option key={f.id} value={f.id}>{f.name} ({f.on})</option>)}
              </select>
              <select aria-label={`Condition ${i + 1}`} value={rule.op} onChange={(e) => update({ op: e.target.value as CustomOp })} className={selectClass}>
                {OPS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
              {rule.op !== "filled" && (field?.options.length ? (
                <select aria-label={`Value ${i + 1}`} value={rule.value} onChange={(e) => update({ value: e.target.value })} className={cn(selectClass, "min-w-28 flex-1")}>
                  <option value="">Choose…</option>
                  {field.options.map((o) => <option key={o} value={o}>{o}</option>)}
                </select>
              ) : (
                <Input aria-label={`Value ${i + 1}`} value={rule.value} onChange={(e) => update({ value: e.target.value })} className="h-8 min-w-24 flex-1 text-xs" />
              ))}
              <PointsInput label={`Field points ${i + 1}`} value={rule.points} onChange={(p) => update({ points: p })} />
              <Remove label={`Remove field rule ${i + 1}`} onClick={() => set("customFields", rules.customFields.filter((_, j) => j !== i))} />
            </Row>
          );
        })}
      </Section>

      <Section title="What they did" hint="Points each time it happens, up to a limit. 0 points means it does not count.">
        <div className="grid gap-x-6 gap-y-2 lg:grid-cols-2">
          {overview.signals.map((signal) => {
            const rule = engagement.get(signal.key);
            return (
              <div key={signal.key} className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="min-w-0 flex-1">{signal.label}</span>
                <span className="flex items-center gap-1.5">
                  <PointsInput label={`${signal.label}: points each`} min={-50} value={rule?.points ?? 0} onChange={(p) => setSignal(signal.key, p, rule?.max ?? Math.abs(p) * 3)} />
                  <span className="text-muted-foreground">each, up to</span>
                  <PointsInput label={`${signal.label}: at most`} min={0} value={rule?.max ?? 0} onChange={(m) => setSignal(signal.key, rule?.points ?? 0, m)} />
                </span>
              </div>
            );
          })}
        </div>
        <div className="flex flex-wrap items-center gap-2 border-t border-border pt-2 text-xs">
          <span>Lead stage:</span>
          {(["contacted", "qualified"] as const).map((stage) => (
            <label key={stage} className="flex items-center gap-1.5">
              <span className="capitalize">{stage}</span>
              <PointsInput label={`${stage} stage points`} value={rules.stages[stage] ?? 0} onChange={(p) => set("stages", { ...rules.stages, [stage]: p })} />
            </label>
          ))}
        </div>
      </Section>

      <Section
        title="Fading when quiet"
        hint="After some days with nothing happening on the lead, its points fade evenly to nothing."
        action={<Switch aria-label="Points fade when quiet" checked={rules.decay !== null} onCheckedChange={(on) => set("decay", on ? { afterDays: 14, fadeDays: 30, appliesTo: "engagement" } : null)} />}
      >
        {rules.decay ? (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span>After</span>
            <PointsInput label="Quiet days before fading" min={1} max={365} value={rules.decay.afterDays} onChange={(v) => set("decay", { ...rules.decay!, afterDays: Math.max(1, v) })} />
            <span>quiet days,</span>
            <select aria-label="What fades" value={rules.decay.appliesTo} onChange={(e) => set("decay", { ...rules.decay!, appliesTo: e.target.value as "engagement" | "all" })} className={selectClass}>
              <option value="engagement">points for what they did</option>
              <option value="all">all positive points</option>
            </select>
            <span>fade to nothing over</span>
            <PointsInput label="Days to fade" min={1} max={365} value={rules.decay.fadeDays} onChange={(v) => set("decay", { ...rules.decay!, fadeDays: Math.max(1, v) })} />
            <span>days.</span>
          </div>
        ) : <p className="text-xs text-muted-foreground">Points never fade.</p>}
      </Section>

      <Section title="Warning signs" hint="Points taken away. Words are matched in the name and what they need.">
        {([
          ["spamWords", "spamPoints", "Looks like spam", "lottery, loan, SEO services"],
          ["jobSeekerWords", "jobSeekerPoints", "Looks like a job seeker", "job, resume, vacancy"],
          ["competitorDomains", "competitorPoints", "Email from a competitor's domain", "rivaltextiles.in"],
        ] as const).map(([listKey, pointsKey, label, placeholder]) => (
          <div key={listKey} className="space-y-1">
            <p className="text-xs font-medium">{label}</p>
            <Row>
              <WordsInput label={label} value={neg[listKey]} placeholder={placeholder} onChange={(w) => setNeg({ [listKey]: w })} />
              <PointsInput label={`${label} points`} min={-100} max={0} value={neg[pointsKey]} onChange={(p) => setNeg({ [pointsKey]: p })} />
            </Row>
          </div>
        ))}
        <label className="flex items-center justify-between gap-2 text-xs">
          <span>Lost this customer before (an earlier lead or deal)</span>
          <PointsInput label="Lost before points" min={-100} max={0} value={neg.lostBeforePoints} onChange={(p) => setNeg({ lostBeforePoints: p })} />
        </label>
      </Section>
    </div>
  );
}
