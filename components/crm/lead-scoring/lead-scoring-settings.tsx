"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { History, Loader2, Save, ShieldAlert } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useSession } from "@/components/auth/session-provider";
import { EmptyState } from "@/components/shared/empty-state";
import { GRADE_LABELS, ScoreReasons } from "@/components/crm/leads/lead-score-badge";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { LeadGrade } from "@/lib/api/types";
import { formatDateTime } from "@/lib/format";
import { can } from "@/lib/permissions";
import { cn } from "@/lib/utils";
import { LearnedPanel } from "./learned-panel";
import { PointsInput, RulesEditor } from "./rules-editor";
import type { Mode, ModelSettings, Overview, Preview, SavedVersion, ScoringModel } from "./types";

const MODES: { value: Mode; label: string; hint: string }[] = [
  { value: "rules", label: "Rules", hint: "Only the points you set below." },
  { value: "learned", label: "Learned", hint: "Only the model learned from your won and lost leads." },
  { value: "blend", label: "Blend", hint: "Your rules and the learned model, weighed together." },
];

const GRADE_TEXT: Record<LeadGrade, string> = { hot: "text-danger", warm: "text-warning", cold: "text-info" };

function Grade({ grade, score }: { grade: LeadGrade | null; score: number | null }) {
  if (score === null || grade === null) return <span className="text-muted-foreground">—</span>;
  return <span className={cn("font-semibold tabular-nums", GRADE_TEXT[grade])}>{GRADE_LABELS[grade]} · {score}</span>;
}

/** What is sent to save or preview: rules rows with no words dropped (the server needs one). */
function body(settings: ModelSettings, extra: Record<string, unknown> = {}) {
  const r = settings.rules;
  return JSON.stringify({
    ...settings,
    rules: {
      ...r,
      keywords: r.keywords.filter((k) => k.words.length),
      locations: r.locations.filter((k) => k.words.length),
      customFields: r.customFields.filter((c) => c.op === "filled" || c.value.trim()),
    },
    ...extra,
  });
}

function fromModel(model: ScoringModel): ModelSettings {
  const { mode, blendLearned, hotAt, warmAt, rules } = model.current;
  return { mode, blendLearned, hotAt, warmAt, rules };
}

function PreviewTable({ preview, loading, error }: { preview: Preview | null; loading: boolean; error: string }) {
  return (
    <section className="border border-border bg-surface">
      <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-2.5">
        <div>
          <h3 className="text-sm font-semibold">Live preview</h3>
          <p className="text-[11px] text-muted-foreground">With these settings, your 10 most recent leads would score… Nothing is saved.</p>
        </div>
        {loading && <Loader2 className="size-4 animate-spin text-muted-foreground" />}
      </div>
      {error && <p role="alert" className="px-4 py-2 text-xs text-danger">The preview could not be worked out: {error}</p>}
      {preview && preview.leads.length === 0 && <p className="px-4 py-3 text-xs text-muted-foreground">No leads use this model yet.</p>}
      {preview && preview.leads.length > 0 && (
        <>
          {preview.method !== "rules" && !preview.learnedReady && <p className="border-b border-border bg-warning-muted px-4 py-2 text-xs text-warning">The learned model is not ready, so these use your rules.</p>}
          <ul className="divide-y divide-border">
            {preview.leads.map((lead) => (
              <li key={lead.leadId} className="grid gap-1.5 px-4 py-2.5 text-xs sm:grid-cols-[minmax(0,1fr)_auto]">
                <div className="min-w-0">
                  <Link href={`/leads/${lead.leadId}`} className="font-medium text-foreground hover:underline">{lead.name}</Link>
                  {lead.company && <span className="text-muted-foreground"> · {lead.company}</span>}
                  <ScoreReasons reasons={lead.reasons} className="mt-1 max-w-md" />
                </div>
                <div className="flex items-start gap-3 whitespace-nowrap sm:flex-col sm:items-end sm:gap-0.5">
                  <span className="text-muted-foreground">Now <Grade grade={lead.currentGrade} score={lead.currentScore} /></span>
                  <span>Would be <Grade grade={lead.grade} score={lead.score} /></span>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function VersionHistory({ modelKey, version }: { modelKey: string; version: number }) {
  const versions = useApi<(SavedVersion & { rules: unknown })[]>(`/crm/lead-scoring/${modelKey}/versions?v=${version}`);
  return (
    <section className="border border-border bg-surface">
      <div className="flex items-center gap-2 border-b border-border px-4 py-2.5">
        <History className="size-4 text-muted-foreground" />
        <h3 className="text-sm font-semibold">Versions</h3>
      </div>
      {versions.error && <p className="px-4 py-2 text-xs text-danger">{versions.error}</p>}
      {versions.data && versions.data.length === 0 && <p className="px-4 py-3 text-xs text-muted-foreground">Never changed: Janus&apos;s starting rules are in use.</p>}
      <ul className="divide-y divide-border">
        {(versions.data ?? []).map((v) => (
          <li key={v.version} className="px-4 py-2 text-xs">
            <p><span className="font-semibold">Version {v.version}</span> · {v.inherits ? "uses the company model" : `${v.mode === "blend" ? `blend (${v.blendLearned}% learned)` : v.mode}, Hot from ${v.hotAt}, Warm from ${v.warmAt}`}</p>
            <p className="text-muted-foreground">{v.savedBy || "Someone"}{v.savedAt ? ` · ${formatDateTime(v.savedAt)}` : ""}{v.note ? ` · “${v.note}”` : ""}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function LeadScoringSettings() {
  const session = useSession();
  const allowed = can(session, "settings:manage");
  const overview = useApi<Overview>(allowed ? "/crm/lead-scoring" : null);
  const [modelKey, setModelKey] = useState("company");
  const model = overview.data?.models.find((m) => m.key === modelKey) ?? overview.data?.models[0];
  const [draft, setDraft] = useState<{ key: string; version: number; settings: ModelSettings; own: boolean } | null>(null);
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [retraining, setRetraining] = useState(false);
  const [preview, setPreview] = useState<{ data: Preview | null; loading: boolean; error: string }>({ data: null, loading: false, error: "" });

  // A different model, or a newer saved version: start the form from it.
  const freshKey = model ? `${model.key}:${model.current.version}:${model.ownModel}` : "";
  const [loadedKey, setLoadedKey] = useState("");
  if (model && freshKey !== loadedKey) {
    setLoadedKey(freshKey);
    setDraft({ key: model.key, version: model.current.version, settings: fromModel(model), own: model.ownModel });
    setNote("");
  }
  const settings = draft?.settings;
  const isCompany = model?.key === "company";
  const usesOwn = isCompany || Boolean(draft?.own);
  const previewBody = useMemo(() => (settings && model && usesOwn ? body(settings) : null), [settings, model, usesOwn]);

  useEffect(() => {
    if (!previewBody || !model) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      setPreview((p) => ({ ...p, loading: true, error: "" }));
      api<Preview>(`/crm/lead-scoring/${model.key}/preview`, { method: "POST", body: previewBody, signal: controller.signal })
        .then((data) => { if (!controller.signal.aborted) setPreview({ data, loading: false, error: "" }); })
        .catch((e) => { if (!controller.signal.aborted) setPreview((p) => ({ ...p, loading: false, error: message(e) })); });
    }, 500);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [previewBody, model]);

  if (!allowed) return <EmptyState icon={ShieldAlert} title="Only admins change lead scoring" description="Ask someone who manages settings in your company." />;
  if (overview.error) return <p role="alert" className="border border-danger/30 bg-danger/10 px-4 py-2.5 text-sm text-danger">Lead scoring could not be read: {overview.error}. Refresh to try again.</p>;
  if (!overview.data || !model || !draft || !settings) return <p className="text-sm text-muted-foreground">Reading your scoring…</p>;

  const set = (patch: Partial<ModelSettings>) => setDraft({ ...draft, settings: { ...settings, ...patch } });
  // A CRM given its own model just now has no learned model of its own until it is saved.
  const learned = model.learned;
  const bandsValid = settings.warmAt < settings.hotAt;

  async function save() {
    if (!model || !draft) return;
    setSaving(true);
    try {
      const result = await api<{ version: number; queued: number }>(`/crm/lead-scoring/${model.key}`, {
        method: "PUT",
        body: body(draft.settings, { inherits: !usesOwn, note }),
      });
      toast.success(`Saved as version ${result.version}. ${result.queued ? `Rescoring ${result.queued} open lead${result.queued === 1 ? "" : "s"} in the background.` : "No open leads to rescore."}`);
      overview.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setSaving(false);
    }
  }

  async function retrain() {
    if (!model) return;
    setRetraining(true);
    try {
      await api(`/crm/lead-scoring/${usesOwn ? model.key : "company"}/retrain`, { method: "POST" });
      toast.success("The worker will retrain it within about ten minutes.");
      overview.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setRetraining(false);
    }
  }

  return (
    <div className="space-y-4 pb-24">
      {overview.data.models.length > 1 && (
        <div className="flex flex-wrap gap-1" role="tablist" aria-label="Scoring model">
          {overview.data.models.map((m) => (
            <button key={m.key} type="button" role="tab" aria-selected={m.key === model.key} onClick={() => setModelKey(m.key)}
              className={cn("border px-3 py-1.5 text-xs", m.key === model.key ? "border-accent bg-accent-muted font-semibold text-accent" : "border-border bg-surface text-muted-foreground hover:text-foreground")}>
              {m.key === "company" ? "Company model" : m.name}{m.key !== "company" && !m.ownModel ? " (company model)" : ""}
            </button>
          ))}
        </div>
      )}

      {!isCompany && (
        <section className="flex flex-wrap items-center justify-between gap-3 border border-border bg-surface px-4 py-3">
          <div className="min-w-0 text-xs">
            <p className="text-sm font-semibold">{model.name}</p>
            <p className="text-muted-foreground">{usesOwn ? "Scores its leads with its own model, set below." : "Scores its leads with the company model. Give it its own to score this pipeline differently."}</p>
          </div>
          <div className="flex gap-1">
            <Button size="sm" variant={usesOwn ? "secondary" : "default"} onClick={() => setDraft({ ...draft, own: false })}>Company model</Button>
            <Button size="sm" variant={usesOwn ? "default" : "secondary"} onClick={() => setDraft({ ...draft, own: true })}>Its own model</Button>
          </div>
        </section>
      )}

      {usesOwn && (
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(320px,420px)]">
          <div className="min-w-0 space-y-3">
            <section className="border border-border bg-surface">
              <div className="border-b border-border px-4 py-2.5">
                <h3 className="text-sm font-semibold">How the score is made</h3>
                <p className="text-[11px] text-muted-foreground">Every lead scores 0 to 100 and is graded Hot, Warm or Cold. {model.saved ? `Version ${model.saved.version}.` : "Janus's starting rules; not changed yet."}</p>
              </div>
              <div className="space-y-3 px-4 py-3">
                <div className="grid gap-2 sm:grid-cols-3">
                  {MODES.map((m) => (
                    <label key={m.value} className={cn("cursor-pointer border px-3 py-2 text-xs", settings.mode === m.value ? "border-accent bg-accent-muted" : "border-border")}>
                      <span className="flex items-center gap-2 font-semibold"><input type="radio" name="mode" checked={settings.mode === m.value} onChange={() => set({ mode: m.value })} />{m.label}</span>
                      <span className="mt-0.5 block text-muted-foreground">{m.hint}</span>
                    </label>
                  ))}
                </div>
                {settings.mode === "blend" && (
                  <label className="flex flex-wrap items-center gap-2 text-xs">
                    <span>Learned model counts for</span>
                    <PointsInput label="Learned share percent" min={0} max={100} value={settings.blendLearned} onChange={(v) => set({ blendLearned: v })} />
                    <span>% and your rules for {100 - settings.blendLearned}%.</span>
                  </label>
                )}
                {settings.mode !== "rules" && learned?.status !== "ready" && <p className="text-xs text-warning">The learned model is not ready yet, so leads are scored with your rules until it is.</p>}
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <span className="font-semibold text-danger">Hot</span><span>from</span>
                  <PointsInput label="Hot from" min={2} max={100} value={settings.hotAt} onChange={(v) => set({ hotAt: v })} />
                  <span className="ml-2 font-semibold text-warning">Warm</span><span>from</span>
                  <PointsInput label="Warm from" min={1} max={99} value={settings.warmAt} onChange={(v) => set({ warmAt: v })} />
                  <span className="ml-2 font-semibold text-info">Cold</span><span>below {settings.warmAt}</span>
                </div>
                {!bandsValid && <p role="alert" className="text-xs text-danger">Warm must start below Hot.</p>}
              </div>
            </section>
            {learned && <LearnedPanel learned={learned} onRetrain={retrain} busy={retraining} />}
            {settings.mode !== "learned" && <RulesEditor key={loadedKey} rules={settings.rules} onChange={(rules) => set({ rules })} overview={overview.data} />}
          </div>
          <div className="min-w-0 space-y-3 xl:sticky xl:top-4 xl:self-start">
            <PreviewTable preview={preview.data} loading={preview.loading} error={preview.error} />
            <VersionHistory modelKey={model.key} version={model.current.version} />
          </div>
        </div>
      )}

      <div className="fixed inset-x-0 bottom-0 z-20 border-t border-border bg-surface/95 px-4 py-2.5 backdrop-blur sm:left-auto sm:right-0 sm:w-auto">
        <div className="flex flex-wrap items-center justify-end gap-2">
          <Input aria-label="What changed" value={note} onChange={(e) => setNote(e.target.value.slice(0, 300))} placeholder="What changed (optional)" className="h-8 w-full text-xs sm:w-64" />
          <Button size="sm" onClick={save} disabled={saving || !bandsValid}>
            {saving ? <Loader2 className="size-3.5 animate-spin" /> : <Save className="size-3.5" />}
            Save {isCompany ? "company model" : usesOwn ? `${model.name}'s model` : `${model.name}: use company model`}
          </Button>
        </div>
      </div>
    </div>
  );
}
