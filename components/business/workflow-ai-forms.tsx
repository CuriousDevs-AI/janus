"use client";

import * as React from "react";
import { Plus, Sparkles, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { CompanyKeyButton } from "@/components/ai/company-key-button";
import type { AiLogEntry, AiMode, AiTool, AutomationCatalog, RunStep } from "@/lib/api/automations-types";

const select = "h-9 w-full min-w-0 border border-input bg-surface px-3 text-sm";
type Config = Record<string, unknown>;
type FieldRow = { key: string; label: string; type: "text" | "number"; saveTo: string };

/** What each permission mode means, in the words the forms use. */
export const MODE_WORDS: [AiMode, string][] = [["allow", "On its own"], ["approval", "Needs approval"], ["off", "Off"]];

/** The AI steps: Ask AI to classify, extract, draft, and AI decides the next step. */
export function AiStepForm({ action, config, given, catalog, onChange }: { action: string; config: Config; given: string[]; catalog?: AutomationCatalog | null; onChange: (config: Config) => void }) {
  const set = (key: string, value: unknown) => onChange({ ...config, [key]: value });
  return <div className="grid gap-4">
    <NoKeyNote catalog={catalog} />
    {action === "ai_classify" && <ClassifyForm config={config} given={given} catalog={catalog} set={set} />}
    {action === "ai_extract" && <ExtractForm config={config} given={given} catalog={catalog} set={set} />}
    {action === "ai_draft" && <DraftForm config={config} set={set} />}
    {action === "ai_decide" && <>
      <div><Label htmlFor="ai-goal">What the AI should aim for</Label>
        <Textarea id="ai-goal" value={String(config.instructions ?? "")} maxLength={2000} onChange={(event) => set("instructions", event.target.value)} className="mt-1 min-h-24 text-sm" placeholder="If they name a quantity, add a call for today and move the lead to Contacted. If they only ask the price, add a WhatsApp draft with our price list." />
      </div>
      <ToolModes tools={catalog?.aiTools ?? []} modes={(config.tools ?? {}) as Record<string, AiMode>} given={given} onChange={(tools) => set("tools", tools)} />
      <p className="text-[11px] text-muted-foreground">The AI picks one action. It acts only on this run&apos;s record, as the person who publishes, and record text is never read as an instruction. An action that needs approval waits for your approvers, in their bell.</p>
    </>}
    <p className="flex items-start gap-1.5 text-[11px] text-muted-foreground"><Sparkles className="mt-0.5 size-3 shrink-0 text-accent" aria-hidden />Uses your company&apos;s AI key; each call shows in AI Usage &amp; Cost. A test calls the AI only when you tick “Try with AI”.</p>
  </div>;
}

function NoKeyNote({ catalog }: { catalog?: AutomationCatalog | null }) {
  if (catalog?.aiKey !== false) return null;
  return <p className="border border-warning/40 bg-warning-muted px-3 py-2 text-xs">Your company has no AI key yet, so this step is skipped and each run says so. <CompanyKeyButton>Add the AI key</CompanyKeyButton>.</p>;
}

/** Which text the AI reads: the whole record, or one text field of it. */
function ReadSelect({ value, given, catalog, onChange }: { value: string; given: string[]; catalog?: AutomationCatalog | null; onChange: (value: string) => void }) {
  const options = given.filter((record) => record !== "ai").flatMap((record) => (catalog?.fields[record] ?? []).filter((f) => f.type === "text").map((f) => ({ token: `{{${record}.${f.key}}}`, label: `${catalog?.records[record] ?? record}: ${f.label}` })));
  return <div><Label htmlFor="ai-read">What the AI reads</Label>
    <select id="ai-read" className={`${select} mt-1`} value={value} onChange={(event) => onChange(event.target.value)}>
      <option value="">The whole record</option>
      {options.map((item) => <option key={item.token} value={item.token}>{item.label}</option>)}
    </select>
    <p className="mt-1 text-[11px] text-muted-foreground">The record&apos;s other details are given too, as data.</p>
  </div>;
}

function SaveAs({ value, fallback, onChange }: { value: string; fallback: string; onChange: (value: string) => void }) {
  const name = value || fallback;
  const bad = !/^[a-z][a-z0-9_]{0,39}$/.test(name);
  return <div><Label htmlFor="ai-save-as">Name the result</Label>
    <Input id="ai-save-as" value={value} placeholder={fallback} maxLength={40} aria-invalid={bad} onChange={(event) => onChange(event.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_"))} className="mt-1" />
    <p className={`mt-1 text-[11px] ${bad ? "text-danger" : "text-muted-foreground"}`}>{bad ? "Small letters, numbers and _ only, starting with a letter." : `Later steps can use it as {{ai.${name}}}, and an If / else can check “AI result: ${name.replaceAll("_", " ")}”.`}</p>
  </div>;
}

function ClassifyForm({ config, given, catalog, set }: { config: Config; given: string[]; catalog?: AutomationCatalog | null; set: (key: string, value: unknown) => void }) {
  const labels = (Array.isArray(config.labels) ? config.labels : []).map(String);
  const [word, setWord] = React.useState("");
  const add = () => {
    const value = word.trim();
    if (!value || labels.some((item) => item.toLowerCase() === value.toLowerCase()) || labels.length >= 12) return;
    set("labels", [...labels, value]);
    setWord("");
  };
  return <>
    <ReadSelect value={String(config.input ?? "")} given={given} catalog={catalog} onChange={(value) => set("input", value)} />
    <div><Label htmlFor="ai-word">Labels to choose from</Label>
      <div className="mt-1 flex flex-wrap gap-1">{labels.map((label) => <span key={label} className="inline-flex items-center gap-1 border border-border bg-surface-2 px-2 py-0.5 text-xs">{label}<button type="button" aria-label={`Remove ${label}`} onClick={() => set("labels", labels.filter((item) => item !== label))} className="text-muted-foreground hover:text-danger"><X className="size-3" /></button></span>)}</div>
      <div className="mt-1.5 flex gap-2"><Input id="ai-word" value={word} maxLength={60} placeholder={labels.length ? "Another label" : "Hot"} onChange={(event) => setWord(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); add(); } }} /><Button type="button" size="sm" variant="secondary" onClick={add} disabled={!word.trim()}><Plus className="size-3.5" />Add</Button></div>
      {labels.length < 2 && <p className="mt-1 text-[11px] text-danger">Give at least two, like Hot, Warm and Cold, or one per product line.</p>}
    </div>
    <div><Label htmlFor="ai-how">How to choose</Label>
      <Textarea id="ai-how" value={String(config.instructions ?? "")} maxLength={2000} onChange={(event) => set("instructions", event.target.value)} className="mt-1 min-h-20 text-sm" placeholder="Hot: they name a quantity and want it this month. Warm: a quantity but no date. Cold: only asking the price." />
    </div>
    <SaveAs value={String(config.saveAs ?? "")} fallback="category" onChange={(value) => set("saveAs", value)} />
  </>;
}

function ExtractForm({ config, given, catalog, set }: { config: Config; given: string[]; catalog?: AutomationCatalog | null; set: (key: string, value: unknown) => void }) {
  const fields = (Array.isArray(config.fields) ? config.fields : []) as FieldRow[];
  const change = (index: number, patch: Partial<FieldRow>) => set("fields", fields.map((f, i) => (i === index ? { ...f, ...patch } : f)));
  const targets = (catalog?.aiSaveTo ?? []).filter((item) => given.includes(item.value.split(".")[0]));
  return <>
    <ReadSelect value={String(config.input ?? "")} given={given} catalog={catalog} onChange={(value) => set("input", value)} />
    <fieldset className="grid gap-2"><legend className="text-sm font-medium">What to pull out</legend>
      {fields.map((f, index) => <div key={index} className="grid gap-2 border border-border p-2">
        <div className="flex gap-2">
          <Input aria-label="Field name" value={f.key} maxLength={40} placeholder="quantity" onChange={(event) => change(index, { key: event.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_"), label: f.label || event.target.value })} />
          <select aria-label="Kind" className={`${select} w-28`} value={f.type} onChange={(event) => change(index, { type: event.target.value as FieldRow["type"] })}><option value="text">Text</option><option value="number">Number</option></select>
          <Button type="button" size="icon" variant="ghost" className="size-9 shrink-0" aria-label={`Remove ${f.key || "field"}`} onClick={() => set("fields", fields.filter((_, i) => i !== index))}><X className="size-3.5" /></Button>
        </div>
        <Input aria-label="What it is" value={f.label} maxLength={80} placeholder="How many pieces they want" onChange={(event) => change(index, { label: event.target.value })} />
        <select aria-label="Also save it" className={select} value={f.saveTo ?? ""} onChange={(event) => change(index, { saveTo: event.target.value })}>
          <option value="">Keep it for later steps only</option>
          {targets.map((item) => <option key={item.value} value={item.value}>Also fill: {item.label} (when empty)</option>)}
        </select>
      </div>)}
      {fields.length < 10 && <Button type="button" size="sm" variant="secondary" className="justify-self-start" onClick={() => set("fields", [...fields, { key: "", label: "", type: "text", saveTo: "" }])}><Plus className="size-3.5" />Add a field</Button>}
      {!fields.length && <p className="text-[11px] text-danger">Add a field, like quantity, city, budget or product.</p>}
    </fieldset>
    <div><Label htmlFor="ai-guide">More guidance <span className="font-normal text-muted-foreground">(optional)</span></Label>
      <Textarea id="ai-guide" value={String(config.instructions ?? "")} maxLength={2000} onChange={(event) => set("instructions", event.target.value)} className="mt-1 min-h-16 text-sm" placeholder="Budget is in rupees; 2 lakh is 200000." />
    </div>
  </>;
}

function DraftForm({ config, set }: { config: Config; set: (key: string, value: unknown) => void }) {
  const channel = String(config.channel ?? "");
  return <>
    <div><Label htmlFor="ai-channel">Draft a</Label>
      <select id="ai-channel" className={`${select} mt-1`} value={channel} onChange={(event) => set("channel", event.target.value)}>
        <option value="">Choose</option><option value="whatsapp">WhatsApp message</option><option value="email">Email</option><option value="note">Note for the team</option>
      </select>
    </div>
    <div><Label htmlFor="ai-write">What it should say</Label>
      <Textarea id="ai-write" value={String(config.instructions ?? "")} maxLength={2000} onChange={(event) => set("instructions", event.target.value)} className="mt-1 min-h-20 text-sm" placeholder="Thank them for the enquiry, confirm the quantity they asked for and ask when they need delivery." />
    </div>
    {channel && channel !== "note" && <div><Label htmlFor="ai-keep">Keep it as</Label>
      <select id="ai-keep" className={`${select} mt-1`} value={String(config.keepAs ?? "note")} onChange={(event) => set("keepAs", event.target.value)}>
        <option value="note">A note on the lead</option>
        <option value="task">A follow-up for the lead&apos;s owner to review and send</option>
      </select>
    </div>}
    <p className="border border-border bg-surface-2 px-3 py-2 text-xs">Never sent to the customer by itself: a person reads it, edits it and sends it.</p>
    <SaveAs value={String(config.saveAs ?? "")} fallback="draft" onChange={(value) => set("saveAs", value)} />
  </>;
}

/** Each tool with its permission mode: on its own, needs approval, or off (never offered). */
export function ToolModes({ tools, modes, given, onChange }: { tools: AiTool[]; modes: Record<string, AiMode>; given: string[]; onChange: (modes: Record<string, AiMode>) => void }) {
  return <fieldset className="grid gap-1.5"><legend className="text-sm font-medium">What it may do</legend>
    {!tools.length && <p className="text-xs text-muted-foreground">Loading…</p>}
    {tools.map((tool) => {
      const blocked = tool.needs && !given.includes(tool.needs);
      const mode = blocked ? "off" : modes[tool.key] ?? "off";
      return <div key={tool.key} className="flex flex-col gap-1.5 border border-border p-2 sm:flex-row sm:items-center sm:justify-between">
        <span className="min-w-0"><span className="block text-sm">{tool.label}</span><span className="block text-[11px] text-muted-foreground">{blocked ? `Needs a ${tool.needs} to work on` : tool.hint}</span></span>
        <span role="radiogroup" aria-label={tool.label} className="grid shrink-0 grid-cols-3 border border-border text-[11px]">
          {MODE_WORDS.filter(([value]) => tool.write || value !== "approval").map(([value, words]) => <button key={value} type="button" role="radio" aria-checked={mode === value} disabled={Boolean(blocked) && value !== "off"} onClick={() => onChange({ ...modes, [tool.key]: value })} className={`px-2 py-1 ${mode === value ? (value === "off" ? "bg-surface-3 font-medium" : "bg-accent-muted font-medium text-accent") : "text-muted-foreground hover:bg-surface-2"} disabled:opacity-50`}>{words}</button>)}
        </span>
      </div>;
    })}
  </fieldset>;
}

/** An AI step's setup in words, for its card on the canvas. */
export function aiSummary(action: string, c: Config): string {
  if (action === "ai_classify") {
    const labels = (Array.isArray(c.labels) ? c.labels : []).map(String);
    return labels.length ? `Choose ${labels.join(" / ")} → {{ai.${String(c.saveAs || "category")}}}` : "Give the labels to choose from";
  }
  if (action === "ai_extract") {
    const fields = (Array.isArray(c.fields) ? c.fields : []) as FieldRow[];
    return fields.length ? `Pull out ${fields.map((f) => f.label || f.key).join(", ")}` : "Choose what to pull out";
  }
  if (action === "ai_draft") {
    const words: Record<string, string> = { whatsapp: "WhatsApp", email: "Email", note: "Note" };
    return c.channel ? `${words[String(c.channel)] ?? "Draft"} draft, kept ${c.keepAs === "task" && c.channel !== "note" ? "for the owner to send" : "as a note"}` : "Choose what to draft";
  }
  if (action === "ai_decide") {
    const modes = (c.tools ?? {}) as Record<string, AiMode>;
    const on = Object.entries(modes).filter(([key, mode]) => key !== "read_crm" && mode === "allow").length;
    const asked = Object.values(modes).filter((mode) => mode === "approval").length;
    return on || asked ? `Chooses among ${on} action${on === 1 ? "" : "s"} it may take${asked ? ` and ${asked} after approval` : ""}` : "Allow at least one action";
  }
  return "";
}

const LOG_WORDS: Record<AiLogEntry["status"], string> = { done: "Done", would_do: "Would do", read: "Read", refused: "Refused", failed: "Could not", needs_approval: "Asked for approval" };
const LOG_TONE: Record<AiLogEntry["status"], string> = { done: "text-success", would_do: "text-success", read: "text-muted-foreground", refused: "text-danger", failed: "text-danger", needs_approval: "text-warning" };

/** What an AI step did: each tool the model called, what it was given and what came of it, and the
 * calls and tokens it used. */
export function AiLog({ step }: { step: RunStep }) {
  const log = step.log ?? [];
  if (!log.length && !step.ai) return null;
  return <div className="mt-1 grid gap-1">
    {log.length > 0 && <ol className="grid gap-1 border-l-2 border-accent/40 pl-2">{log.map((entry, index) => <li key={index} className="text-[11px]">
      <span className="font-medium">{entry.label}</span> <span className={LOG_TONE[entry.status] ?? ""}>· {LOG_WORDS[entry.status] ?? entry.status}{entry.approvedBy ? ` (approved by ${entry.approvedBy})` : ""}</span>
      {entry.input && <span className="block text-muted-foreground">Asked: {entry.input}</span>}
      {entry.result && entry.status !== "read" && <span className="block">{entry.result}</span>}
    </li>)}</ol>}
    {step.ai && <p className="text-[11px] text-muted-foreground">{step.ai.calls ?? 0} AI call{step.ai.calls === 1 ? "" : "s"}{step.ai.failed ? ` (${step.ai.failed} failed)` : ""} · {(step.ai.tokens ?? 0).toLocaleString("en-IN")} tokens{step.ai.costUsd ? ` · $${Number(step.ai.costUsd).toFixed(4)}` : ""}</p>}
  </div>;
}
