"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, ArrowDown, ArrowUp, Eye, Loader2, Plus, Save, Trash2, X } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { Lead } from "@/lib/api/types";
import type { SequenceDetail, SequenceOptions, StepDraft, StepKind, StepPreview, TemplateOption } from "@/lib/api/sequences-types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { KIND, describeDelay, newDraft, splitDelay, stepPayload, toDraft } from "./format";

const TEMPLATE_STATUS: Record<string, string> = {
  approved: "Approved",
  submitted: "Waiting for Meta approval",
  pending_review: "Waiting for Meta approval",
  pending: "Waiting for Meta approval",
  rejected: "Rejected by Meta",
  paused: "Paused by Meta",
  disabled: "Disabled by Meta",
  draft: "Not sent to Meta yet",
  active: "Not sent to Meta yet",
  ready: "Not sent to Meta yet",
};

/** Problems in the steps being edited, checked here so they show before saving. */
function localProblems(steps: StepDraft[], templates: Map<string, TemplateOption>): Map<number, string> {
  const out = new Map<number, string>();
  steps.forEach((step, i) => {
    const template = step.templateId ? templates.get(step.templateId) : undefined;
    if (step.kind === "whatsapp") {
      if (!template && !step.config.text.trim()) out.set(i, "Choose an approved template or write a message");
      else if (template && !template.approved) out.set(i, `Template ${TEMPLATE_STATUS[template.status]?.toLowerCase() ?? template.status}`);
      else if (template && template.placeholders.length > step.config.parameters.filter(Boolean).length) out.set(i, "Choose a value for each {{n}} in the template");
    } else if (step.kind === "email") {
      if (!template) out.set(i, "Choose an email template");
    } else if (!step.config.subject.trim()) out.set(i, `Say what the ${step.kind} is about`);
  });
  return out;
}

/** The step editor opens in a sheet only on phone widths; wider screens show it beside the list. */
const narrow = () => typeof window !== "undefined" && window.matchMedia("(max-width: 767px)").matches;

export function StepsBuilder({ seq, options, onSaved }: { seq: SequenceDetail; options: SequenceOptions; onSaved: (next: SequenceDetail) => void }) {
  const [steps, setSteps] = useState<StepDraft[]>(() => seq.steps.map(toDraft));
  const [saved, setSaved] = useState(() => JSON.stringify(seq.steps.map(toDraft).map(stepPayload)));
  const [selected, setSelected] = useState<number | null>(seq.steps.length ? 0 : null);
  const [sheetOpen, setSheetOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const editable = seq.canEdit;
  const templates = useMemo(() => new Map(options.templates.map((t) => [t.id, t])), [options.templates]);
  const dirty = JSON.stringify(steps.map(stepPayload)) !== saved;
  const problems = localProblems(steps, templates);
  const businessDays = seq.settings.businessDaysOnly;

  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  function update(index: number, change: Partial<StepDraft> | ((s: StepDraft) => StepDraft)) {
    setSteps((current) => current.map((s, i) => (i === index ? (typeof change === "function" ? change(s) : { ...s, ...change }) : s)));
  }

  function add(kind: StepKind) {
    setSteps((current) => [...current, newDraft(kind, current.length === 0)]);
    setSelected(steps.length);
    setSheetOpen(narrow());
  }

  function move(index: number, by: -1 | 1) {
    const target = index + by;
    if (target < 0 || target >= steps.length) return;
    setSteps((current) => {
      const next = [...current];
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
    setSelected(target);
  }

  function remove(index: number) {
    setSteps((current) => current.filter((_, i) => i !== index));
    setSelected((current) => (current === null ? null : current >= index ? Math.max(0, current - 1) : current));
  }

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const next = await api<SequenceDetail>(`/sequences/${seq.id}/steps`, { method: "PUT", body: JSON.stringify({ steps: steps.map(stepPayload) }) });
      setSaved(JSON.stringify(steps.map(stepPayload)));
      onSaved(next);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  const current = selected !== null ? steps[selected] : undefined;
  const editor = current && selected !== null && (
    <StepEditor
      key={current.key}
      seqId={seq.id}
      index={selected}
      step={current}
      steps={steps}
      options={options}
      templates={templates}
      editable={editable}
      businessDays={businessDays}
      onChange={(change) => update(selected, change)}
    />
  );

  return (
    <div className="flex flex-col gap-4">
      {seq.liveOnCurrentVersion > 0 && editable && (
        <p className="border border-info/30 bg-info-muted px-3 py-2 text-[13px] text-info">
          {seq.liveOnCurrentVersion} {seq.liveOnCurrentVersion === 1 ? "person is" : "people are"} going through version {seq.version}. Saving changed steps creates version {seq.version + 1}; they finish the steps they started with.
        </p>
      )}
      <div className="grid gap-4 md:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <section aria-label="Steps" className="flex flex-col gap-2">
          {steps.length === 0 ? (
            <div className="flex flex-col items-start gap-2 border border-dashed border-border p-4 text-[13px]">
              <p className="font-medium">Add the first step</p>
              <p className="text-xs text-muted-foreground">Most sequences start with a WhatsApp message right away, then a call the next working day.</p>
            </div>
          ) : (
            <ol className="flex flex-col">
              {steps.map((step, i) => {
                const meta = KIND[step.kind];
                const Icon = meta.icon;
                const template = step.templateId ? templates.get(step.templateId) : undefined;
                const problem = problems.get(i);
                const summary =
                  step.kind === "whatsapp"
                    ? template
                      ? template.name
                      : step.config.text.split("\n")[0] || "No message yet"
                    : step.kind === "email"
                      ? template?.name ?? "No template yet"
                      : step.config.subject || "No subject yet";
                return (
                  <li key={step.key} className="flex flex-col">
                    <p className="ml-4 border-l border-dashed border-border py-1.5 pl-4 text-xs text-muted-foreground">
                      {i === 0 ? describeDelay(step.delayMinutes, businessDays).replace("After", "After enrolling,") : describeDelay(step.delayMinutes, businessDays)}
                    </p>
                    <div
                      role="button"
                      tabIndex={0}
                      aria-pressed={selected === i}
                      onClick={() => {
                        setSelected(i);
                        setSheetOpen(narrow());
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          setSelected(i);
                          setSheetOpen(narrow());
                        }
                      }}
                      className={cn(
                        "flex items-start gap-3 border bg-surface p-3 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        selected === i ? "border-accent ring-1 ring-accent" : "border-border hover:bg-surface-2",
                      )}
                    >
                      <span className="inline-flex size-8 shrink-0 items-center justify-center border border-border bg-surface-2">
                        <Icon className={`size-4 ${meta.tone}`} />
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center gap-2 text-[13px] font-medium">
                          Step {i + 1} · {meta.label}
                          {template && step.kind === "whatsapp" && (
                            <Badge variant={template.approved ? "success" : "warning"}>{template.approved ? "Approved" : TEMPLATE_STATUS[template.status] ?? template.status}</Badge>
                          )}
                        </span>
                        <span className="block truncate text-xs text-muted-foreground">{summary}</span>
                        {problem && (
                          <span className="mt-1 flex items-center gap-1 text-xs text-danger">
                            <AlertTriangle className="size-3" />
                            {problem}
                          </span>
                        )}
                      </span>
                      {editable && (
                        <span className="flex shrink-0 flex-col gap-0.5" onClick={(e) => e.stopPropagation()}>
                          <button type="button" aria-label={`Move step ${i + 1} up`} disabled={i === 0} onClick={() => move(i, -1)} className="p-1 text-muted-foreground hover:text-foreground disabled:opacity-30"><ArrowUp className="size-3.5" /></button>
                          <button type="button" aria-label={`Move step ${i + 1} down`} disabled={i === steps.length - 1} onClick={() => move(i, 1)} className="p-1 text-muted-foreground hover:text-foreground disabled:opacity-30"><ArrowDown className="size-3.5" /></button>
                          <button type="button" aria-label={`Remove step ${i + 1}`} onClick={() => remove(i)} className="p-1 text-muted-foreground hover:text-danger"><Trash2 className="size-3.5" /></button>
                        </span>
                      )}
                    </div>
                  </li>
                );
              })}
            </ol>
          )}
          {editable && (
            <div className="flex flex-wrap gap-2 pt-2">
              {(["whatsapp", "call", "email", "task"] as StepKind[]).map((kind) => {
                const Icon = KIND[kind].icon;
                return (
                  <Button key={kind} variant="secondary" size="sm" onClick={() => add(kind)} disabled={steps.length >= 25}>
                    <Plus />
                    <Icon className={KIND[kind].tone} />
                    {KIND[kind].label}
                  </Button>
                );
              })}
            </div>
          )}
        </section>

        <section aria-label="Step details" className="hidden md:block">
          {editor ?? (
            <div className="flex h-full min-h-40 items-center justify-center border border-dashed border-border p-6 text-center text-[13px] text-muted-foreground">
              {steps.length ? "Choose a step to change it." : "Add a step to start."}
            </div>
          )}
        </section>
      </div>

      <Sheet open={sheetOpen && !!current} onOpenChange={setSheetOpen}>
        <SheetContent className="md:hidden">
          <SheetHeader>
            <SheetTitle>{current ? `Step ${(selected ?? 0) + 1} · ${KIND[current.kind].label}` : "Step"}</SheetTitle>
            <SheetDescription>Changes are kept here until you save the steps.</SheetDescription>
          </SheetHeader>
          <SheetBody>{editor}</SheetBody>
        </SheetContent>
      </Sheet>

      {editable && (
        <div className="sticky bottom-0 z-10 -mx-4 flex flex-wrap items-center justify-end gap-3 border-t border-border bg-surface/95 px-4 py-3 backdrop-blur sm:-mx-6 sm:px-6">
          {error && <p role="alert" className="mr-auto text-xs text-danger">{error}</p>}
          {!error && dirty && <p className="mr-auto text-xs text-warning">You have unsaved changes.</p>}
          {dirty && (
            <Button
              variant="ghost"
              onClick={() => {
                setSteps(seq.steps.map(toDraft));
                setSelected(seq.steps.length ? 0 : null);
              }}
            >
              <X />
              Discard
            </Button>
          )}
          <Button onClick={() => void save()} disabled={busy || !dirty}>
            {busy ? <Loader2 className="animate-spin" /> : <Save />}
            {busy ? "Saving…" : "Save steps"}
          </Button>
        </div>
      )}
    </div>
  );
}

function StepEditor({
  seqId,
  index,
  step,
  steps,
  options,
  templates,
  editable,
  businessDays,
  onChange,
}: {
  seqId: string;
  index: number;
  step: StepDraft;
  steps: StepDraft[];
  options: SequenceOptions;
  templates: Map<string, TemplateOption>;
  editable: boolean;
  businessDays: boolean;
  onChange: (change: Partial<StepDraft> | ((s: StepDraft) => StepDraft)) => void;
}) {
  const { days, hours } = splitDelay(step.delayMinutes);
  const choices = options.templates.filter((t) => t.channel === step.kind);
  const template = step.templateId ? templates.get(step.templateId) : undefined;
  const config = step.config;
  const setConfig = (change: Partial<StepDraft["config"]>) => onChange((s) => ({ ...s, config: { ...s.config, ...change } }));
  const firstEmail = steps.findIndex((s) => s.kind === "email") === index;

  return (
    <div className="flex flex-col gap-4 border border-border bg-surface p-4">
      <fieldset disabled={!editable} className="flex flex-col gap-4">
        <div className="flex flex-col gap-1.5">
          <Label>{index === 0 ? "Wait after enrolling" : "Wait after the step before"}</Label>
          <div className="flex items-center gap-2 text-[13px]">
            <Input type="number" inputMode="numeric" min={0} max={90} value={days} onChange={(e) => onChange({ delayMinutes: Math.min(90, Math.max(0, Number(e.target.value) || 0)) * 1440 + hours * 60 })} className="w-20" aria-label="Days" />
            <span>{businessDays ? "working days" : "days"}</span>
            <Input type="number" inputMode="numeric" min={0} max={23} value={hours} onChange={(e) => onChange({ delayMinutes: days * 1440 + Math.min(23, Math.max(0, Number(e.target.value) || 0)) * 60 })} className="w-20" aria-label="Hours" />
            <span>hours</span>
          </div>
          <p className="text-xs text-muted-foreground">Sent in the sequence&apos;s send window; a time outside it moves to the next window.</p>
        </div>

        {(step.kind === "whatsapp" || step.kind === "email") && (
          <div className="flex flex-col gap-1.5">
            <Label>{step.kind === "whatsapp" ? "Approved template (outside the 24-hour window)" : "Email template"}</Label>
            <Select
              value={step.templateId ?? "none"}
              onValueChange={(value) => onChange((s) => ({ ...s, templateId: value === "none" ? null : value, config: { ...s.config, parameters: [] } }))}
            >
              <SelectTrigger>
                <SelectValue placeholder="Choose a template" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="none">{step.kind === "whatsapp" ? "No template: text only" : "Choose a template"}</SelectItem>
                {choices.map((t) => (
                  <SelectItem key={t.id} value={t.id} disabled={!t.approved}>
                    {t.name} · {t.language}
                    {!t.approved && ` (${TEMPLATE_STATUS[t.status] ?? t.status})`}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {choices.length === 0 && (
              <p className="text-xs text-muted-foreground">
                No {step.kind === "whatsapp" ? "WhatsApp" : "email"} templates yet. Create one in <Link href="/templates" className="text-accent hover:underline">Templates</Link>
                {step.kind === "whatsapp" ? " and send it to Meta for approval." : "."}
              </p>
            )}
            {template && step.kind === "whatsapp" && (
              <p className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                {template.category && <Badge variant="outline" className="capitalize">{template.category}</Badge>}
                {template.costPerMessage !== null && (
                  <span>
                    Meta&apos;s list price in India: about {template.costCurrency === "INR" ? "₹" : `${template.costCurrency} `}
                    {template.costPerMessage.toFixed(4)} a message
                  </span>
                )}
              </p>
            )}
          </div>
        )}

        {step.kind === "whatsapp" && template && template.placeholders.length > 0 && (
          <div className="flex flex-col gap-2">
            <Label>Fill in the template</Label>
            {template.placeholders.map((n, i) => (
              <div key={n} className="flex items-center gap-2 text-[13px]">
                <code className="w-12 shrink-0 text-xs text-muted-foreground">{`{{${n}}}`}</code>
                <Select
                  value={config.parameters[i] || "none"}
                  onValueChange={(value) => {
                    const next = [...config.parameters];
                    next[i] = value === "none" ? "" : value;
                    setConfig({ parameters: next });
                  }}
                >
                  <SelectTrigger className="flex-1">
                    <SelectValue placeholder="Choose a value" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="none">Choose a value</SelectItem>
                    {options.variables.map((v) => (
                      <SelectItem key={v.key} value={v.key}>
                        {v.group}: {v.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            ))}
          </div>
        )}

        {step.kind === "whatsapp" && (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`text-${step.key}`}>Message when the customer wrote in the last 24 hours</Label>
            <Textarea id={`text-${step.key}`} rows={4} value={config.text} onChange={(e) => setConfig({ text: e.target.value })} maxLength={4096} placeholder="Hi {{contact.first_name}}, thanks for your enquiry. When is a good time to talk?" />
            <VariablePicker options={options} onPick={(key) => setConfig({ text: `${config.text}{{${key}}}` })} />
            <p className="text-xs text-muted-foreground">
              WhatsApp lets a business send free text only within 24 hours of the customer&apos;s last message. Outside that window Janus sends the template{template ? "" : "; with no template, this step is skipped for that person"}.
            </p>
          </div>
        )}

        {step.kind === "email" && (
          <>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`subject-${step.key}`}>Subject (leave empty to use the template&apos;s)</Label>
              <Input id={`subject-${step.key}`} value={config.subject} onChange={(e) => setConfig({ subject: e.target.value })} maxLength={300} placeholder={template?.subject || "Subject"} />
            </div>
            <label className="flex items-start gap-2 text-[13px]">
              <Checkbox checked={!firstEmail && config.threaded} disabled={firstEmail} onCheckedChange={(v) => setConfig({ threaded: Boolean(v) })} />
              <span>
                Reply in the same thread
                <span className="block text-xs text-muted-foreground">{firstEmail ? "The first email starts the thread." : "Sent as “Re:” to the earlier email, so it stays in one conversation."}</span>
              </span>
            </label>
            <p className="text-xs text-muted-foreground">Every email carries an unsubscribe link and one-click unsubscribe headers.</p>
          </>
        )}

        {(step.kind === "call" || step.kind === "task") && (
          <>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`subject-${step.key}`}>{step.kind === "call" ? "Call" : "Task"}</Label>
              <Input id={`subject-${step.key}`} value={config.subject} onChange={(e) => setConfig({ subject: e.target.value })} maxLength={300} placeholder={step.kind === "call" ? "Call {{contact.first_name}} about the quote" : "Send the brochure"} />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`script-${step.key}`}>{step.kind === "call" ? "Script or points to cover" : "Instructions"}</Label>
              <Textarea id={`script-${step.key}`} rows={4} value={config.instructions} onChange={(e) => setConfig({ instructions: e.target.value })} maxLength={4000} />
              <VariablePicker options={options} onPick={(key) => setConfig({ instructions: `${config.instructions}{{${key}}}` })} />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="flex flex-col gap-1.5">
                <Label>Priority</Label>
                <Select value={config.priority} onValueChange={(v) => setConfig({ priority: v as StepDraft["config"]["priority"] })}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="low">Low</SelectItem>
                    <SelectItem value="normal">Normal</SelectItem>
                    <SelectItem value="high">High</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={`due-${step.key}`}>Due within (hours)</Label>
                <Input id={`due-${step.key}`} type="number" min={1} max={720} value={config.dueInHours} onChange={(e) => setConfig({ dueInHours: Math.min(720, Math.max(1, Number(e.target.value) || 1)) })} />
              </div>
            </div>
            <label className="flex items-start gap-2 text-[13px]">
              <Checkbox checked={config.waitForCompletion} onCheckedChange={(v) => setConfig({ waitForCompletion: Boolean(v) })} />
              <span>
                Wait until it is done
                <span className="block text-xs text-muted-foreground">The next step&apos;s wait starts when the {step.kind} is logged. Calls are never dialled automatically.</span>
              </span>
            </label>
          </>
        )}
      </fieldset>
      <StepPreviewBox seqId={seqId} index={index} steps={steps} />
    </div>
  );
}

function VariablePicker({ options, onPick }: { options: SequenceOptions; onPick: (key: string) => void }) {
  return (
    <Select value="" onValueChange={onPick}>
      <SelectTrigger className="h-7 w-fit gap-1 text-xs" aria-label="Insert a field">
        <SelectValue placeholder="+ Insert a field" />
      </SelectTrigger>
      <SelectContent>
        {options.variables.map((v) => (
          <SelectItem key={v.key} value={v.key}>
            {v.group}: {v.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function StepPreviewBox({ seqId, index, steps }: { seqId: string; index: number; steps: StepDraft[] }) {
  const [query, setQuery] = useState("");
  const [lead, setLead] = useState<{ id: string; name: string } | null>(null);
  const [preview, setPreview] = useState<StepPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const matches = useApi<Lead[]>(query.trim().length >= 2 && !lead ? `/leads?limit=6&q=${encodeURIComponent(query.trim())}` : null);

  async function show(forLead: { id: string } | null) {
    setBusy(true);
    setError(null);
    try {
      setPreview(await api<StepPreview>(`/sequences/${seqId}/preview`, { method: "POST", body: JSON.stringify({ position: index, steps: steps.map(stepPayload), ...(forLead ? { leadId: forLead.id } : {}) }) }));
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-2 border-t border-border pt-3">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="secondary" onClick={() => void show(lead)} disabled={busy}>
          {busy ? <Loader2 className="animate-spin" /> : <Eye />}
          Preview
        </Button>
        {lead ? (
          <span className="flex items-center gap-1 text-xs">
            as <b>{lead.name}</b>
            <button type="button" aria-label="Preview with sample values instead" className="p-0.5 text-muted-foreground hover:text-foreground" onClick={() => setLead(null)}><X className="size-3" /></button>
          </span>
        ) : (
          <div className="relative min-w-40 flex-1">
            <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="with a lead (optional)" className="h-7 text-xs" aria-label="Preview with a lead" />
            {(matches.data ?? []).length > 0 && (
              <ul className="absolute z-20 mt-1 w-full border border-border bg-surface shadow-lg">
                {(matches.data ?? []).map((l) => (
                  <li key={l.id}>
                    <button
                      type="button"
                      className="block w-full truncate px-2 py-1.5 text-left text-xs hover:bg-surface-2"
                      onClick={() => {
                        const chosen = { id: l.id, name: l.contactName || l.phone || l.email || `Lead ${l.id}` };
                        setLead(chosen);
                        setQuery("");
                        void show(chosen);
                      }}
                    >
                      {l.contactName || l.phone || l.email} {l.company ? `· ${l.company}` : ""}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
      {error && <p role="alert" className="text-xs text-danger">{error}</p>}
      {preview && (
        <div className="flex flex-col gap-1 border border-border bg-surface-2 p-3 text-[13px]">
          <p className="text-[11px] uppercase tracking-wide text-muted-foreground">
            {preview.sample ? "With sample values" : `For ${preview.leadName}`} ·{" "}
            {preview.mode === "template" ? "WhatsApp template" : preview.mode === "text" ? "WhatsApp message (inside 24 hours)" : preview.mode === "email" ? "Email" : "Task"}
          </p>
          {preview.subject && <p className="font-medium">{preview.subject}</p>}
          <p className="whitespace-pre-wrap">{preview.body || <span className="text-muted-foreground">Nothing to show yet.</span>}</p>
          {preview.missing.length > 0 && <p className="text-xs text-warning">Empty for this lead: {preview.missing.join(", ")}</p>}
        </div>
      )}
    </div>
  );
}
