"use client";

import * as React from "react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useApi } from "@/lib/api/use-api";
import type { AutomationCatalog } from "@/lib/api/automations-types";

type Member = { user_id: string; name: string };
const select = "h-9 w-full min-w-0 border border-input bg-surface px-3 text-sm";
export const CHAT_TRIGGERS = ["chat_started", "chat_message", "chat_overdue", "chat_closed", "chat_opted_out"];

function Field({ label, id, hint, children }: { label: string; id: string; hint?: string; children: React.ReactNode }) {
  return <div className="grid gap-1.5"><Label htmlFor={id}>{label}</Label>{children}{hint && <p className="text-[11px] text-muted-foreground">{hint}</p>}</div>;
}

/** What a trigger is, in words: "When a lead comes in · only IndiaMART". */
export function triggerWords(trigger: Record<string, unknown>, catalog?: AutomationCatalog | null) {
  const type = String(trigger.type ?? "");
  const found = catalog?.triggers.find((item) => item.type === type);
  const label = found?.label ?? (type ? type.replaceAll("_", " ") : "Not set");
  const filters: string[] = [];
  const sources = Array.isArray(trigger.sources) ? (trigger.sources as string[]) : [];
  if (sources.length) {
    const names = catalog?.choices["lead.source"] ?? [];
    filters.push("only " + sources.map((s) => names.find((n) => n.value === s)?.label ?? s).join(", "));
  }
  if (trigger.workspaceId) filters.push("in " + (catalog?.choices.workspace.find((w) => w.value === String(trigger.workspaceId))?.label ?? "one workspace"));
  if (trigger.owner === "unassigned") filters.push("with no owner");
  else if (trigger.owner) filters.push("for one owner");
  if (trigger.stage) filters.push("to " + (catalog?.choices["deal.stage"]?.find((s) => s.value === trigger.stage)?.label ?? String(trigger.stage)));
  if (trigger.keyword) filters.push(`with “${String(trigger.keyword)}”`);
  if (trigger.hours === "outside") filters.push("outside working hours");
  if (trigger.reason) filters.push("closed as " + String(trigger.reason).replaceAll("_", " "));
  return filters.length ? `${label} · ${filters.join(" · ")}` : label;
}

/**
 * How a workflow starts: the event, grouped by record, and its filters. Lead triggers can keep to
 * some sources, one CRM workspace and an owner (or none); deal triggers to a workspace, an owner and,
 * for a stage change, the stage it moved to; chat triggers keep their own filters.
 */
export function TriggerForm({ trigger, catalog, onChange }: { trigger: Record<string, unknown>; catalog: AutomationCatalog | null | undefined; onChange: (trigger: Record<string, unknown>) => void }) {
  const type = String(trigger.type ?? "manual");
  const spec = catalog?.triggers.find((item) => item.type === type);
  const filters = new Set(spec?.filters ?? []);
  const members = useApi<Member[]>(filters.has("owner") ? "/members/directory" : null);
  const groups = Array.from(new Set((catalog?.triggers ?? []).map((item) => item.group)));
  const set = (key: string, value: unknown) => {
    const next = { ...trigger, [key]: value };
    if (value === "" || value === undefined || (Array.isArray(value) && !value.length)) delete next[key];
    onChange(next);
  };
  const sources = Array.isArray(trigger.sources) ? (trigger.sources as string[]) : [];

  return <div className="grid gap-4">
    <Field label="Starts" id="trigger-type" hint={spec?.record ? `Each run is about one ${catalog?.records[spec.record] ?? spec.record}; its steps can use ${spec.gives.map((g) => catalog?.records[g] ?? g).join(" and ")} fields.` : "You start it from this page with Run now."}>
      <select id="trigger-type" className={select} value={type} onChange={(event) => onChange({ type: event.target.value })}>
        {groups.map((group) => <optgroup key={group} label={group}>{catalog!.triggers.filter((item) => item.group === group).map((item) => <option key={item.type} value={item.type}>{item.label}</option>)}</optgroup>)}
      </select>
    </Field>
    {filters.has("sources") && <fieldset className="grid gap-1.5">
      <legend className="mb-1 text-xs font-medium">Only leads from</legend>
      <div className="grid grid-cols-2 gap-x-3 gap-y-1.5">{(catalog?.choices["lead.source"] ?? []).map((item) => <label key={item.value} className="flex items-center gap-2 text-xs"><input type="checkbox" checked={sources.includes(item.value)} onChange={(event) => set("sources", event.target.checked ? [...sources, item.value] : sources.filter((s) => s !== item.value))} />{item.label}</label>)}</div>
      <p className="text-[11px] text-muted-foreground">{sources.length ? "Leads from other sources do not start it." : "None ticked: every lead starts it."}</p>
    </fieldset>}
    {filters.has("stage") && <Field label="Only when it moves to" id="trigger-stage">
      <select id="trigger-stage" className={select} value={String(trigger.stage ?? "")} onChange={(event) => set("stage", event.target.value)}>
        <option value="">Any stage</option>
        {(catalog?.choices["deal.stage"] ?? []).map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
      </select>
    </Field>}
    {filters.has("workspaceId") && (catalog?.choices.workspace.length ?? 0) > 1 && <Field label="Only in the CRM workspace" id="trigger-workspace">
      <select id="trigger-workspace" className={select} value={String(trigger.workspaceId ?? "")} onChange={(event) => set("workspaceId", event.target.value)}>
        <option value="">Any workspace</option>
        {catalog!.choices.workspace.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
      </select>
    </Field>}
    {filters.has("owner") && <Field label="Only when the owner is" id="trigger-owner">
      <select id="trigger-owner" className={select} value={String(trigger.owner ?? "")} onChange={(event) => set("owner", event.target.value)}>
        <option value="">Anyone</option>
        <option value="unassigned">Nobody yet (unassigned)</option>
        {(members.data ?? []).map((item) => <option key={item.user_id} value={item.user_id}>{item.name}</option>)}
      </select>
    </Field>}
    {CHAT_TRIGGERS.includes(type) && <ChatTriggerFilters trigger={trigger} onTrigger={onChange} />}
  </div>;
}

function ChatTriggerFilters({ trigger, onTrigger }: { trigger: Record<string, unknown>; onTrigger: (trigger: Record<string, unknown>) => void }) {
  const numbers = useApi<{ id: string; label: string; displayPhone: string }[]>("/whatsapp/numbers");
  const set = (key: string, value: unknown) => onTrigger({ ...trigger, [key]: value || undefined });
  const type = String(trigger.type);
  const afterHours = trigger.hours === "outside";
  return <div className="grid gap-3 border-t border-border pt-3">
    <Field label="Only on" id="trigger-number"><select id="trigger-number" value={String(trigger.numberId ?? "")} onChange={(e) => set("numberId", e.target.value)} className={select}><option value="">Any number or inbox</option>{(numbers.data ?? []).map((n) => <option key={n.id} value={n.id}>{n.label || n.displayPhone}</option>)}</select></Field>
    {type === "chat_message" && <Field label="Only when the message has the word" id="trigger-keyword"><Input id="trigger-keyword" value={String(trigger.keyword ?? "")} maxLength={60} placeholder="price" onChange={(e) => set("keyword", e.target.value)} /></Field>}
    {type === "chat_closed" && <Field label="Only when closed as" id="trigger-reason"><select id="trigger-reason" value={String(trigger.reason ?? "")} onChange={(e) => set("reason", e.target.value)} className={select}><option value="">Any reason</option>{[["resolved", "Resolved"], ["deal_won", "Deal won"], ["deal_lost", "Deal lost"], ["no_response", "No response"], ["spam", "Spam"]].map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></Field>}
    {(type === "chat_message" || type === "chat_started") && <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={afterHours} onChange={(e) => onTrigger({ ...trigger, hours: e.target.checked ? "outside" : undefined, from: trigger.from ?? "09:30", to: trigger.to ?? "18:30" })} /> Only outside working hours (India time)</label>}
    {afterHours && <div className="grid grid-cols-3 gap-2"><Field label="Opens" id="trigger-from"><Input type="time" id="trigger-from" value={String(trigger.from ?? "09:30")} onChange={(e) => set("from", e.target.value)} /></Field><Field label="Closes" id="trigger-to"><Input type="time" id="trigger-to" value={String(trigger.to ?? "18:30")} onChange={(e) => set("to", e.target.value)} /></Field><Field label="Days" id="trigger-days"><select id="trigger-days" value={String(trigger.days ?? "")} onChange={(e) => set("days", e.target.value)} className="h-9 w-full border border-input bg-surface px-2 text-sm"><option value="">Mon–Sat</option><option value="all">Every day</option></select></Field></div>}
  </div>;
}
