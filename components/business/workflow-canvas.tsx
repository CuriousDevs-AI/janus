"use client";

import * as React from "react";
import dynamic from "next/dynamic";
import { AlertTriangle, ArrowDown, ArrowUp, Bell, BellRing, Bot, Check, CheckSquare, Clock, FileSearch, GitBranch, Handshake, Loader2, Mail, MessageSquare, PenLine, PencilLine, Plus, Search, ShieldCheck, Sparkles, Tag, Trash2, UserCheck, Webhook, X, Zap } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import type { FlowCanvasProps } from "@/components/business/workflow-flow";
import { triggerWords } from "@/components/business/workflow-trigger-form";
import { readable } from "@/components/business/step-config-form";
import { aiSummary } from "@/components/business/workflow-ai-forms";
import { pathKey, withAiVariables, type AutomationCatalog, type CatalogStep, type RunStep, type StepPath, type WorkflowStep } from "@/lib/api/automations-types";
import { formatMoney } from "@/lib/format";

export const STEP_ICONS: Record<string, React.ComponentType<{ className?: string }>> = {
  condition: GitBranch,
  wait: Clock,
  approval: ShieldCheck,
  send_notification: Bell,
  create_task: CheckSquare,
  update_lead_stage: ArrowUp,
  assign_owner: UserCheck,
  create_activity: CheckSquare,
  add_tag: Tag,
  create_deal: Handshake,
  notify_person: BellRing,
  send_email: Mail,
  call_webhook: Webhook,
  update_deal: PencilLine,
  ai_classify: Sparkles,
  ai_extract: FileSearch,
  ai_draft: PenLine,
  ai_decide: Bot,
};

/** Who a Notify or Email step is for, in words. */
function recipient(c: Record<string, unknown>) {
  const to = String(c.to ?? "");
  return to === "owner" ? "the owner" : to === "runner" ? "the person it runs as" : to === "customer" ? "the customer" : to ? String(c.toName || "a team member") : "";
}

/** A step's setup in words, for its card: "Assign to Priya", "Wait 2 days". */
export function stepSummary(step: WorkflowStep, catalog?: AutomationCatalog | null): string {
  const c = step.config ?? {};
  const choice = (key: string, value: unknown) => catalog?.choices[key]?.find((item) => item.value === String(value))?.label ?? String(value ?? "");
  switch (step.action) {
    case "condition": {
      const rules = (Array.isArray(c.rules) ? c.rules : []) as { field: string; op: string; value?: string; valueLabel?: string }[];
      if (!rules.length) return "Nothing to check yet";
      const words = rules.map((rule) => {
        const [record, key] = rule.field.split(".");
        const field = catalog?.fields[record]?.find((f) => f.key === key);
        const op = catalog?.operators.find((o) => o.op === rule.op)?.label ?? rule.op;
        const value = rule.op === "is_empty" || rule.op === "not_empty" ? "" : ` ${rule.valueLabel ?? (field?.type === "money" ? formatMoney(Number(rule.value ?? 0)) : rule.value ?? "")}`;
        return `${field ? `${catalog?.records[record] ?? record} ${field.label.toLowerCase()}` : "a field"} ${op}${value}`;
      });
      return "If " + words.join(c.match === "any" ? " or " : " and ");
    }
    case "wait":
      if (c.mode === "until") {
        const target = catalog?.waitUntil.find((item) => item.field === c.field)?.label ?? "a date";
        const offset = Number(c.offsetDays ?? 0);
        return `Wait until ${offset ? `${Math.abs(offset)} day${Math.abs(offset) === 1 ? "" : "s"} ${offset < 0 ? "before" : "after"} ` : ""}the ${target.toLowerCase()}, ${String(c.at ?? "10:00")}`;
      }
      return c.amount ? `Wait ${String(c.amount)} ${Number(c.amount) === 1 ? String(c.unit ?? "days").replace(/s$/, "") : String(c.unit ?? "days")}` : "Set how long to wait";
    case "approval": return "Waits until someone approves the run";
    case "send_notification": return c.channel ? `#${String(c.channel)}: ${readable(String(c.message ?? ""))}` : "Choose a channel";
    case "create_task": return c.project ? `${readable(String(c.title ?? ""))} in ${String(c.project)}` : "Choose a project";
    case "update_lead_stage": return c.stage ? `Move the lead to ${choice("leadStageTargets", c.stage)}` : "Choose a stage";
    case "assign_owner": return c.ownerId === "round_robin" ? "To the next person in the CRM's round robin" : c.ownerId ? `Assign the lead to ${String(c.ownerName || catalog?.choices.assignableOwners?.find((p) => p.value === String(c.ownerId))?.label || "a chosen person")}` : "Choose who gets the lead";
    case "create_activity": return c.activityType ? `${String(c.activityType).replace(/^./, (s) => s.toUpperCase())}: ${readable(String(c.subject ?? ""))}` : "Choose the type";
    case "add_tag": return c.tagName ? `Tag “${String(c.tagName)}”` : "Name the tag";
    case "enroll_in_sequence": return c.sequenceId ? `Add the lead to “${String(c.sequenceName || "the chosen sequence")}”` : "Choose a sequence";
    case "create_deal": return `${c.name ? readable(String(c.name)) : "Deal named after the lead"}${c.amount ? ` · ${formatMoney(Number(c.amount))}` : ""}`;
    case "send_chat_message": return c.templateName ? `Template ${String(c.templateName)}` : readable(String(c.message ?? "Write the message"));
    case "assign_chat": return c.assignTo === "round_robin" ? "To the next available person" : c.assignTo ? "To a chosen person" : "Choose who gets it";
    case "add_chat_note": return readable(String(c.note ?? "Write the note"));
    case "tag_chat": return c.tagName ? `Tag “${String(c.tagName)}”` : "Name the tag";
    case "close_chat": return c.reason ? `Close as ${String(c.reason).replaceAll("_", " ")}` : "Choose why";
    case "summarize_chat": return "AI summary saved as a note";
    case "ai_classify": case "ai_extract": case "ai_draft": case "ai_decide": return aiSummary(step.action, c);
    case "notify_person": return c.to ? `Tell ${recipient(c)}: ${readable(String(c.title ?? "")) || "write what to tell them"}` : "Choose who to tell";
    case "send_email": return c.to ? `Email ${recipient(c)}${c.subject ? `: ${readable(String(c.subject))}` : c.templateId ? " with a template" : ""}` : "Choose who gets the email";
    case "call_webhook": {
      try { return c.url ? `POST the record to ${new URL(String(c.url)).hostname}` : "Enter the address"; } catch { return "Enter a valid https address"; }
    }
    case "update_deal": {
      const parts = [
        c.stage ? `stage to ${choice("deal.stage", c.stage)}` : "",
        c.closeDate ? `close on ${String(c.closeDate)}` : c.closeInDays !== undefined && c.closeInDays !== "" ? `close in ${String(c.closeInDays)} days` : "",
        c.amount ? `value ${formatMoney(Number(c.amount))}` : "",
        c.ownerId ? `owner ${String(c.ownerName || "a chosen person")}` : "",
        c.nextStep ? `next step “${readable(String(c.nextStep))}”` : "",
      ].filter(Boolean);
      return parts.length ? `Set ${parts.join(", ")}` : "Choose what to change";
    }
    default: return "Janus does not carry out this step";
  }
}

export type CanvasProps = {
  trigger: Record<string, unknown>;
  steps: WorkflowStep[];
  catalog?: AutomationCatalog | null;
  selected: string;
  onSelect: (key: string, focus?: boolean) => void;
  onAdd: (listPath: StepPath, at: number) => void;
  onMove: (path: StepPath, by: -1 | 1) => void;
  onRemove: (path: StepPath) => void;
  results?: Map<string, RunStep>;
  problems: string[];
};

// React Flow measures and draws in the browser, so the node editor loads on the client only.
const WorkflowFlow = dynamic(() => import("@/components/business/workflow-flow"), { ssr: false, loading: () => <p className="flex size-full items-center justify-center text-sm text-muted-foreground"><Loader2 className="mr-2 size-4 animate-spin" aria-hidden />Loading the canvas…</p> });

const WIDE = "(min-width: 768px)";
const subscribeWide = (notify: () => void) => { const query = window.matchMedia(WIDE); query.addEventListener("change", notify); return () => query.removeEventListener("change", notify); };

/** The workflow editor's canvas: a node editor from tablet width up, the vertical list on a phone. */
export function WorkflowCanvas(props: FlowCanvasProps) {
  const wide = React.useSyncExternalStore(subscribeWide, () => window.matchMedia(WIDE).matches, () => true);
  if (!wide) return <div className="border border-border bg-surface-2/40 p-3"><WorkflowStepList {...props} /></div>;
  return <div className={`${props.tall ? "h-full" : "h-[calc(100vh-17rem)]"} min-h-[480px] border border-border bg-surface-2/40`}><WorkflowFlow {...props} /></div>;
}

/** The workflow drawn top to bottom (phones): its trigger, then its steps; an If/else draws its Yes and No
 * branches side by side (one under the other on a phone), each with its own steps. */
export function WorkflowStepList(base: CanvasProps) {
  // If/else rules on what an AI step set read "AI result temperature is Hot".
  const props = { ...base, catalog: withAiVariables(base.catalog, base.steps) };
  const { trigger, catalog, selected, onSelect } = props;
  return <div className="@container mx-auto flex w-full max-w-[760px] flex-col items-stretch">
    <button type="button" onClick={() => onSelect("trigger")} className={`flex items-start gap-3 border bg-surface p-3 text-left transition-colors hover:border-accent-border ${selected === "trigger" ? "border-accent ring-1 ring-accent" : "border-border"}`}>
      <span className="flex size-8 shrink-0 items-center justify-center bg-accent-muted text-accent"><Zap className="size-4" aria-hidden /></span>
      <span className="min-w-0"><span className="block text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Starts</span><span className="block text-sm font-medium">{triggerWords(trigger, catalog)}</span></span>
    </button>
    <StepList {...props} items={props.steps} listPath={[]} depth={0} />
  </div>;
}

function Connector() { return <div className="mx-auto h-4 w-px bg-border-strong" aria-hidden />; }

function AddButton({ onClick, label }: { onClick: () => void; label: string }) {
  return <div className="flex flex-col items-center"><Connector /><button type="button" onClick={onClick} aria-label={label} title={label} className="flex size-7 items-center justify-center border border-dashed border-border-strong bg-surface text-muted-foreground hover:border-accent hover:text-accent"><Plus className="size-3.5" /></button></div>;
}

function StepList(props: CanvasProps & { items: WorkflowStep[]; listPath: StepPath; depth: number }) {
  const { items, listPath, onAdd } = props;
  return <>
    {items.map((step, index) => {
      const path: StepPath = [...listPath, index];
      return <React.Fragment key={step.id}>
        <AddButton onClick={() => onAdd(listPath, index)} label={`Add a step before ${index + 1}`} />
        <StepCard {...props} step={step} path={path} first={index === 0} last={index === items.length - 1} />
      </React.Fragment>;
    })}
    <AddButton onClick={() => onAdd(listPath, items.length)} label={listPath.length ? `Add a step to the ${listPath[listPath.length - 1] === "yes" ? "Yes" : "No"} branch` : "Add a step at the end"} />
  </>;
}

function ResultLine({ result }: { result?: RunStep }) {
  if (!result) return null;
  const bad = result.status === "would_fail" || result.status === "failed" || result.status === "refused";
  return <p className={`mt-2 flex items-start gap-1.5 border-t border-border pt-2 text-xs ${bad ? "text-danger" : "text-success"}`}>
    {bad ? <X className="mt-0.5 size-3.5 shrink-0" aria-hidden /> : <Check className="mt-0.5 size-3.5 shrink-0" aria-hidden />}
    <span>{bad ? result.error?.message ?? "Would fail" : result.detail}</span>
  </p>;
}

function StepCard(props: CanvasProps & { step: WorkflowStep; path: StepPath; first: boolean; last: boolean; depth: number }) {
  const { step, path, catalog, selected, onSelect, onMove, onRemove, results, problems, first, last, depth } = props;
  const key = pathKey(path);
  const spec = catalog?.actions.find((item) => item.type === step.action);
  const Icon = STEP_ICONS[step.action] ?? MessageSquare;
  const label = labelOf(path);
  // "Step 1: …" or "Step 1 needs …" is this step's; "Step 1 › Yes › 2: …" belongs to a step inside it.
  const issue = problems.find((text) => text.startsWith(label) && /^(:| (?!›))/.test(text.slice(label.length)));
  const active = selected === key;
  const card = <div className={`group border bg-surface transition-colors ${active ? "border-accent ring-1 ring-accent" : issue ? "border-warning/60" : "border-border"} ${step.disabled ? "opacity-60" : ""}`}>
    <div className="flex items-start gap-1 p-3">
    <button type="button" onClick={() => onSelect(key)} className="flex min-w-0 flex-1 items-start gap-3 text-left">
      <span className={`flex size-8 shrink-0 items-center justify-center ${step.action === "condition" ? "bg-info-muted text-info" : step.action === "wait" || step.action === "approval" ? "bg-warning-muted text-warning" : spec?.ai ? "bg-accent-muted text-accent" : "bg-surface-3 text-foreground"}`}><Icon className="size-4" aria-hidden /></span>
      <span className="min-w-0">
        <span className="block text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">{label}{step.disabled ? " · switched off" : ""}</span>
        <span className="block text-sm font-medium">{step.title || spec?.label || step.action.replaceAll("_", " ")}</span>
        <span className="mt-0.5 block break-words text-xs text-muted-foreground">{stepSummary(step, catalog)}</span>
        {issue && <span className="mt-1 flex items-start gap-1 text-xs text-warning"><AlertTriangle className="mt-0.5 size-3 shrink-0" aria-hidden />{issue.slice(label.length).replace(/^:\s*/, "")}</span>}
        {spec?.ai && catalog?.aiKey === false && !step.disabled && <span className="mt-1 flex items-start gap-1 text-xs text-warning"><AlertTriangle className="mt-0.5 size-3 shrink-0" aria-hidden />No AI key yet: this step is skipped until one is added.</span>}
      </span>
    </button>
    <div className="-mr-1.5 -mt-1.5 flex shrink-0 gap-0.5">
      <Button size="icon" variant="ghost" className="size-7" aria-label={`Move ${label} up`} disabled={first} onClick={() => onMove(path, -1)}><ArrowUp className="size-3.5" /></Button>
      <Button size="icon" variant="ghost" className="size-7" aria-label={`Move ${label} down`} disabled={last} onClick={() => onMove(path, 1)}><ArrowDown className="size-3.5" /></Button>
      <Button size="icon" variant="ghost" className="size-7 text-muted-foreground hover:text-danger" aria-label={`Delete ${label}`} onClick={() => onRemove(path)}><Trash2 className="size-3.5" /></Button>
    </div>
    </div>
    {results && <div className="px-3 pb-3"><ResultLine result={results.get(key)} /></div>}
  </div>;
  if (step.action !== "condition") return card;
  const taken = results?.get(key)?.branch;
  return <div className="flex flex-col">
    {card}
    <div className={`mt-0 grid gap-3 border-x border-b border-dashed border-border-strong bg-surface-2/40 p-2 ${depth < 1 ? "@xl:grid-cols-2" : ""}`}>
      {(["yes", "no"] as const).map((branch) => <section key={branch} aria-label={`${label} ${branch === "yes" ? "Yes" : "No"} branch`} className={`min-w-0 border bg-background p-2 ${taken === branch ? "border-success" : "border-border"}`}>
        <p className={`text-[11px] font-semibold uppercase tracking-wide ${branch === "yes" ? "text-success" : "text-muted-foreground"}`}>{branch === "yes" ? "Yes" : "No"}{taken === branch ? " · the test went this way" : ""}</p>
        {(step[branch] ?? []).length === 0 && <p className="mt-1 text-xs text-muted-foreground">{branch === "yes" ? "Nothing yet: add what happens when it matches." : "Nothing: the run carries on after the If/else."}</p>}
        <StepList {...props} items={step[branch] ?? []} listPath={[...path, branch]} depth={depth + 1} />
      </section>)}
    </div>
  </div>;
}

function labelOf(path: StepPath) {
  return path.map((part, i) => (i === 0 ? `Step ${Number(part) + 1}` : part === "yes" ? "Yes" : part === "no" ? "No" : String(Number(part) + 1))).join(" › ");
}


type PickerProps = { catalog?: AutomationCatalog | null; gives: string[]; depth: number; onPick: (step: CatalogStep) => void };

/** Choosing a step to add: a search box over the steps, grouped; arrow keys and Enter pick one. A
 * step the trigger cannot give a record to says why and cannot be picked. */
export function StepPicker({ open, onOpenChange, ...props }: PickerProps & { open: boolean; onOpenChange: (open: boolean) => void }) {
  return <Dialog open={open} onOpenChange={onOpenChange}>
    {/* The body mounts with each opening, so the search starts empty every time. */}
    <DialogContent className="flex max-h-[88vh] max-w-2xl flex-col gap-3"><PickerBody {...props} /></DialogContent>
  </Dialog>;
}

function PickerBody({ catalog, gives, depth, onPick }: PickerProps) {
  const [query, setQuery] = React.useState("");
  const [active, setActive] = React.useState(0);
  const list = React.useRef<HTMLDivElement>(null);
  const steps = catalog?.actions ?? [];
  // Each word typed must start a word of the step's name (best) or of its description or group.
  const words = query.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
  const tokens = (text: string) => text.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
  const scored = steps.map((item, order) => {
    const name = tokens(item.label), rest = tokens(`${item.hint} ${item.group}`);
    let score = 0;
    for (const word of words) {
      if (name.some((token) => token.startsWith(word))) continue;
      if (rest.some((token) => token.startsWith(word))) { score += 1; continue; }
      return null;
    }
    return { item, score, order };
  }).filter((entry): entry is { item: CatalogStep; score: number; order: number } => entry !== null)
    .sort((a, b) => a.score - b.score || a.order - b.order);
  const shown = scored.map((entry) => entry.item);
  const blockedWhy = (item: CatalogStep) => item.needs && !gives.includes(item.needs) ? `Needs a workflow that starts from a ${catalog?.records[item.needs] ?? item.needs}` : item.type === "condition" && depth >= 2 ? "If/else can be inside at most one other" : null;
  // Groups in order of their best match, so the closest step is at the top.
  const groups = Array.from(new Set(shown.map((item) => item.group)));
  // In the order on screen, so the arrow keys follow it; steps that cannot be added are passed over.
  const pickable = groups.flatMap((group) => shown.filter((item) => item.group === group && !blockedWhy(item)));
  const current = pickable.length ? pickable[Math.min(active, pickable.length - 1)] : undefined;
  React.useEffect(() => { if (current) list.current?.querySelector(`[data-step-type="${current.type}"]`)?.scrollIntoView({ block: "nearest" }); }, [current]);
  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!pickable.length) return;
      const at = Math.min(active, pickable.length - 1);
      setActive((at + (event.key === "ArrowDown" ? 1 : -1) + pickable.length) % pickable.length);
    } else if (event.key === "Enter" && current && !(event.target instanceof HTMLButtonElement)) { event.preventDefault(); onPick(current); }
  };
  return <div className="flex min-h-0 flex-col gap-3" onKeyDown={onKeyDown}>
    <DialogHeader><DialogTitle>Add a step</DialogTitle><DialogDescription>Steps run one after another. An If/else splits the run into Yes and No.</DialogDescription></DialogHeader>
    <div className="relative"><Search className="absolute left-2.5 top-2.5 size-4 text-muted-foreground" aria-hidden /><Input autoFocus role="combobox" aria-expanded aria-label="Search steps" placeholder="Search steps: assign, email, wait, AI…" value={query} onChange={(event) => { setQuery(event.target.value); setActive(0); }} className="h-9 pl-8" aria-controls="step-picker-list" aria-activedescendant={current ? `step-option-${current.type}` : undefined} /></div>
    <div ref={list} id="step-picker-list" role="listbox" aria-label="Steps" className="-mx-1 min-h-0 flex-1 overflow-y-auto px-1 pb-1">
      {!steps.length ? <p className="text-sm text-muted-foreground">Loading steps…</p> : !shown.length ? <p className="py-6 text-center text-sm text-muted-foreground">No step matches “{query.trim()}”.</p> : <div className="grid gap-4">{groups.map((group) => <section key={group} role="group" aria-label={group}>
        <h3 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{group}</h3>
        <div className="grid gap-2 sm:grid-cols-2">{shown.filter((item) => item.group === group).map((item) => {
          const blocked = blockedWhy(item);
          const Icon = STEP_ICONS[item.type] ?? MessageSquare;
          const isActive = current?.type === item.type;
          return <button key={item.type} id={`step-option-${item.type}`} data-step-type={item.type} role="option" aria-selected={isActive} aria-disabled={Boolean(blocked)} type="button" disabled={Boolean(blocked)} onClick={() => onPick(item)} onMouseMove={() => { const at = pickable.indexOf(item); if (at >= 0 && at !== active) setActive(at); }} className={`flex items-start gap-2.5 border p-2.5 text-left disabled:cursor-not-allowed disabled:opacity-55 ${isActive ? "border-accent bg-accent-muted" : "border-border bg-surface hover:border-accent-border"}`}>
            <Icon className={`mt-0.5 size-4 shrink-0 ${item.ai ? "text-accent" : "text-muted-foreground"}`} aria-hidden />
            <span className="min-w-0"><span className="flex items-center gap-1 text-sm font-medium">{item.label}{item.ai && <Sparkles className="size-3 text-accent" aria-label="AI step" />}</span><span className="block text-xs text-muted-foreground">{blocked ?? item.hint}</span>{item.outbound && !blocked && <span className="mt-0.5 block text-[11px] text-warning">Messages customers</span>}</span>
          </button>;
        })}</div>
      </section>)}</div>}
    </div>
    <p className="hidden text-[11px] text-muted-foreground sm:block">↑ ↓ to move · Enter to add · Esc to close</p>
  </div>;
}
