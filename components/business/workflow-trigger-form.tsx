"use client";

import * as React from "react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useApi } from "@/lib/api/use-api";
import type { AutomationCatalog } from "@/lib/api/automations-types";

type Member = { user_id: string; name: string };
const select = "h-9 w-full min-w-0 border border-input bg-surface px-3 text-sm";
export const CHAT_TRIGGERS = ["chat_started", "chat_message", "chat_overdue", "chat_closed", "chat_opted_out"];
/** Triggers that start on the worker's clock: their settings come before any filter. */
export const QUIET_TRIGGERS = ["lead_quiet", "deal_quiet"];
export const SCHEDULE_TRIGGERS = ["schedule", "schedule_leads", "schedule_deals"];
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const OPEN_LEAD_STAGES = ["new", "contacted", "qualified"];

/** What a new trigger of a kind starts with, so it is ready to publish once its steps are. */
export function triggerDefaults(type: string): Record<string, unknown> {
  if (QUIET_TRIGGERS.includes(type)) return { type, days: 3 };
  if (type === "schedule") return { type, frequency: "daily", at: "09:00" };
  if (type === "schedule_leads") return { type, frequency: "daily", at: "09:30", match: "follow_up_due" };
  if (type === "schedule_deals") return { type, frequency: "weekly", weekday: 0, at: "09:30", match: "closing_this_week" };
  return { type };
}

/** "every Monday at 9:30 AM", in the company's time zone. */
export function scheduleWords(trigger: Record<string, unknown>) {
  const [h, m] = String(trigger.at ?? "").split(":").map(Number);
  if (!Number.isFinite(h) || !Number.isFinite(m)) return "on a schedule";
  const clock = `${((h + 11) % 12) + 1}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
  if (trigger.frequency === "weekly") return `every ${WEEKDAYS[Number(trigger.weekday ?? 0) % 7]} at ${clock}`;
  if (trigger.frequency === "monthly") {
    const day = Number(trigger.monthDay ?? 1);
    const suffix = day % 100 >= 11 && day % 100 <= 13 ? "th" : ({ 1: "st", 2: "nd", 3: "rd" } as Record<number, string>)[day % 10] ?? "th";
    return `on the ${day}${suffix} of every month at ${clock}`;
  }
  return `every day at ${clock}`;
}

/** Why a time trigger cannot run yet, in words, as the server says it. */
export function triggerProblem(trigger: Record<string, unknown>): string | null {
  const type = String(trigger.type ?? "");
  if (QUIET_TRIGGERS.includes(type)) {
    const days = Number(trigger.days);
    if (!Number.isInteger(days) || days < 1 || days > 90) return "Set how many days without activity, from 1 to 90.";
  }
  if (SCHEDULE_TRIGGERS.includes(type)) {
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(String(trigger.at ?? ""))) return "Choose the time it runs, like 09:30.";
    const day = Number(trigger.monthDay);
    if (trigger.frequency === "monthly" && (!Number.isInteger(day) || day < 1 || day > 31)) return "Choose the date of the month it runs, from 1 to 31.";
  }
  return null;
}

function Field({ label, id, hint, children }: { label: string; id: string; hint?: string; children: React.ReactNode }) {
  return <div className="grid gap-1.5"><Label htmlFor={id}>{label}</Label>{children}{hint && <p className="text-[11px] text-muted-foreground">{hint}</p>}</div>;
}

/** What a trigger is, in words: "When a lead comes in · only IndiaMART". */
export function triggerWords(trigger: Record<string, unknown>, catalog?: AutomationCatalog | null) {
  const type = String(trigger.type ?? "");
  const found = catalog?.triggers.find((item) => item.type === type);
  let label = found?.label ?? (type ? type.replaceAll("_", " ") : "Not set");
  const record = found?.record ?? (type.startsWith("lead") || type === "schedule_leads" ? "lead" : "deal");
  const stages = catalog?.choices[`${record}.stage`] ?? [];
  const stageName = (value: unknown) => stages.find((s) => s.value === value)?.label ?? String(value);
  if (QUIET_TRIGGERS.includes(type)) label = `When a ${record} has no activity for ${String(trigger.days ?? "some")} days`;
  if (SCHEDULE_TRIGGERS.includes(type)) {
    const matches = catalog?.choices[record === "lead" ? "scheduleLeads" : "scheduleDeals"] ?? [];
    const which = type === "schedule" ? "one run" : `for each: ${(matches.find((m) => m.value === trigger.match)?.label ?? `matching ${record}s`).toLowerCase()}`;
    label = `${scheduleWords(trigger).replace(/^./, (c) => c.toUpperCase())}, ${which}`;
  }
  const filters: string[] = [];
  const sources = Array.isArray(trigger.sources) ? (trigger.sources as string[]) : [];
  if (sources.length) {
    const names = catalog?.choices["lead.source"] ?? [];
    filters.push("only " + sources.map((s) => names.find((n) => n.value === s)?.label ?? s).join(", "));
  }
  if (trigger.workspaceId) filters.push("in " + (catalog?.choices.workspace.find((w) => w.value === String(trigger.workspaceId))?.label ?? "one workspace"));
  if (trigger.owner === "unassigned") filters.push("with no owner");
  else if (trigger.owner) filters.push("for one owner");
  if (trigger.fromStage) filters.push("from " + stageName(trigger.fromStage));
  if (trigger.stage) filters.push((type.endsWith("stage_changed") ? "to " : "at ") + stageName(trigger.stage));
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
      <select id="trigger-type" className={select} value={type} onChange={(event) => onChange(triggerDefaults(event.target.value))}>
        {groups.map((group) => <optgroup key={group} label={group}>{catalog!.triggers.filter((item) => item.group === group).map((item) => <option key={item.type} value={item.type}>{item.label}</option>)}</optgroup>)}
      </select>
    </Field>
    {filters.has("days") && <QuietSetting trigger={trigger} record={spec?.record ?? "lead"} set={set} />}
    {filters.has("schedule") && <ScheduleSetting trigger={trigger} catalog={catalog} set={set} />}
    {filters.has("match") && <Field label={`Run for each ${spec?.record ?? "record"}`} id="trigger-match" hint="Checked each time it runs; each one gets its own run, at most 1,000 a time.">
      <select id="trigger-match" className={select} value={String(trigger.match ?? "")} onChange={(event) => set("match", event.target.value)}>
        <option value="">Choose which</option>
        {(catalog?.choices[spec?.record === "lead" ? "scheduleLeads" : "scheduleDeals"] ?? []).map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
      </select>
    </Field>}
    {filters.has("fromStage") && <Field label="Only when it moves from" id="trigger-from-stage">
      <select id="trigger-from-stage" className={select} value={String(trigger.fromStage ?? "")} onChange={(event) => set("fromStage", event.target.value)}>
        <option value="">Any stage</option>
        {(catalog?.choices[`${spec?.record ?? "deal"}.stage`] ?? []).map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
      </select>
    </Field>}
    {filters.has("sources") && <fieldset className="grid gap-1.5">
      <legend className="mb-1 text-xs font-medium">Only leads from</legend>
      <div className="grid grid-cols-2 gap-x-3 gap-y-1.5">{(catalog?.choices["lead.source"] ?? []).map((item) => <label key={item.value} className="flex items-center gap-2 text-xs"><input type="checkbox" checked={sources.includes(item.value)} onChange={(event) => set("sources", event.target.checked ? [...sources, item.value] : sources.filter((s) => s !== item.value))} />{item.label}</label>)}</div>
      <p className="text-[11px] text-muted-foreground">{sources.length ? "Leads from other sources do not start it." : "None ticked: every lead starts it."}</p>
    </fieldset>}
    {filters.has("stage") && <Field label={type.endsWith("stage_changed") ? "Only when it moves to" : "Only at the stage"} id="trigger-stage" hint={type.endsWith("stage_changed") ? undefined : `Won, lost and converted ${spec?.record ?? "record"}s never start it.`}>
      <select id="trigger-stage" className={select} value={String(trigger.stage ?? "")} onChange={(event) => set("stage", event.target.value)}>
        <option value="">{type.endsWith("stage_changed") ? "Any stage" : "Any open stage"}</option>
        {(catalog?.choices[`${spec?.record ?? "deal"}.stage`] ?? []).filter((item) => type.endsWith("stage_changed") || (spec?.record === "lead" ? OPEN_LEAD_STAGES.includes(item.value) : !["won", "lost"].includes(item.value))).map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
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

/** How many quiet days start it, and what counts as activity. */
function QuietSetting({ trigger, record, set }: { trigger: Record<string, unknown>; record: string; set: (key: string, value: unknown) => void }) {
  const problem = triggerProblem(trigger);
  return <div className="grid gap-1.5">
    <Label htmlFor="trigger-days">Days without activity</Label>
    <div className="flex items-center gap-2">
      <Input id="trigger-days" type="number" min={1} max={90} inputMode="numeric" className="w-24" value={String(trigger.days ?? "")} aria-invalid={Boolean(problem)} aria-describedby="trigger-days-hint" onChange={(event) => set("days", event.target.value === "" ? "" : Math.round(Number(event.target.value)))} />
      <span className="text-sm text-muted-foreground">days</span>
    </div>
    {problem && <p className="text-[11px] text-danger">{problem}</p>}
    <p id="trigger-days-hint" className="text-[11px] text-muted-foreground">{record === "lead"
      ? "Activity is a call, meeting, note, chat message or stage change. A lead with a follow-up date still ahead is not quiet. It starts once per quiet stretch, and again only after someone works the lead and it goes quiet again."
      : "Activity is any change to the deal, or anything done on its lead. It starts once per quiet stretch, and again only after the deal is worked and goes quiet again."} Checked about every 15 minutes.</p>
  </div>;
}

/** When a schedule runs, in the company's time zone. */
function ScheduleSetting({ trigger, catalog, set }: { trigger: Record<string, unknown>; catalog: AutomationCatalog | null | undefined; set: (key: string, value: unknown) => void }) {
  const frequency = String(trigger.frequency ?? "daily");
  const problem = triggerProblem(trigger);
  return <fieldset className="grid gap-3 border border-border p-3">
    <legend className="px-1 text-xs font-medium">When it runs</legend>
    <div className="grid grid-cols-2 gap-3">
      <Field label="How often" id="trigger-frequency">
        <select id="trigger-frequency" className={select} value={frequency} onChange={(event) => set("frequency", event.target.value)}>
          <option value="daily">Every day</option>
          <option value="weekly">Every week</option>
          <option value="monthly">Every month</option>
        </select>
      </Field>
      <Field label="At" id="trigger-at"><Input id="trigger-at" type="time" value={String(trigger.at ?? "")} onChange={(event) => set("at", event.target.value)} /></Field>
    </div>
    {frequency === "weekly" && <Field label="On" id="trigger-weekday">
      <select id="trigger-weekday" className={select} value={String(trigger.weekday ?? 0)} onChange={(event) => set("weekday", Number(event.target.value))}>
        {(catalog?.choices.weekday ?? WEEKDAYS.map((label, value) => ({ value: String(value), label }))).map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
      </select>
    </Field>}
    {frequency === "monthly" && <Field label="On the date" id="trigger-month-day" hint="On a date a month does not have (like the 31st), it runs on the month's last day.">
      <Input id="trigger-month-day" type="number" min={1} max={31} inputMode="numeric" className="w-24" value={String(trigger.monthDay ?? "")} onChange={(event) => set("monthDay", event.target.value === "" ? "" : Math.round(Number(event.target.value)))} />
    </Field>}
    {problem && <p className="text-[11px] text-danger">{problem}</p>}
    <p className="text-[11px] text-muted-foreground">Runs {scheduleWords(trigger)}, {catalog?.timezone ? `${catalog.timezone.replace("Asia/Kolkata", "India")} time` : "in your company's time zone"} (Settings → Company). The first run is the next one after you publish; a run missed while Janus was down runs late, never twice.</p>
  </fieldset>;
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
