"use client";

import * as React from "react";
import { Copy, Eye, Plus, RefreshCw, X } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { SequenceListItem } from "@/lib/api/sequences-types";
import { withAiVariables, type AutomationCatalog, type Choice, type RecordField, type Rule, type WorkflowStep } from "@/lib/api/automations-types";
import { AiStepForm } from "@/components/business/workflow-ai-forms";

export { CHAT_TRIGGERS } from "@/components/business/workflow-trigger-form";

type Channel = { id: string; kind: string; name: string | null; joined: boolean };
type Project = { external_key: string; name: string; status: string };
type Member = { user_id: string; name: string };
type EmailTemplate = { id: string; name: string; status: string; subject: string };
const CLOSE_REASONS: [string, string][] = [["resolved", "Resolved"], ["deal_won", "Deal won"], ["deal_lost", "Deal lost"], ["no_response", "No response"], ["spam", "Spam"], ["duplicate", "Duplicate"], ["other", "Other"]];
const select = "h-9 w-full min-w-0 border border-input bg-surface px-3 text-sm";

/** Text with the record's fields shown as [lead's name] instead of {{lead.name}}. */
export function readable(text: string) {
  return text.replace(/\{\{\s*([a-z_]+)\.([a-z_]+)\s*\}\}/g, (_, record: string, field: string) => `[${record.replaceAll("_", " ")}'s ${field.replaceAll("_", " ")}]`);
}

/** The records a trigger gives its steps, from the catalog. */
export function givenRecords(trigger: string, catalog?: AutomationCatalog | null) {
  return catalog?.triggers.find((item) => item.type === trigger)?.gives ?? [];
}

function FieldChips({ given, catalog, onInsert }: { given: string[]; catalog?: AutomationCatalog | null; onInsert: (token: string) => void }) {
  const chips: [string, string][] = [
    ...given.flatMap((record) => (catalog?.fields[record] ?? []).map((field): [string, string] => [`{{${record}.${field.key}}}`, given.length > 1 ? `${catalog?.records[record] ?? record}: ${field.label}` : field.label])),
    ["{{workflow.name}}", "Workflow name"],
  ];
  return <div className="flex max-h-28 flex-wrap gap-1 overflow-y-auto">{chips.map(([token, label]) => <button key={token} type="button" onClick={() => onInsert(token)} className="border border-border bg-surface-2 px-2 py-0.5 text-[11px] hover:border-accent-border hover:text-accent">+ {label}</button>)}</div>;
}

/** A text field whose record fields can be put in with chips, and read back in words. */
function TokenText({ id, label, value, onChange, given, catalog, multiline, optional, maxLength, placeholder, problem }: { id: string; label: string; value: string; onChange: (value: string) => void; given: string[]; catalog?: AutomationCatalog | null; multiline?: boolean; optional?: boolean; maxLength: number; placeholder?: string; problem?: string | null }) {
  const ref = React.useRef<HTMLTextAreaElement | HTMLInputElement | null>(null);
  const insert = (token: string) => {
    const at = ref.current?.selectionStart ?? value.length;
    onChange(value.slice(0, at) + token + value.slice(at));
  };
  const common = { id, value, maxLength, placeholder, "aria-invalid": Boolean(problem), onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => onChange(event.target.value) };
  return <div>
    <Label htmlFor={id}>{label}{optional && <span className="font-normal text-muted-foreground"> (optional)</span>}</Label>
    {multiline ? <Textarea {...common} ref={(node) => { ref.current = node; }} className="mt-1 min-h-24 text-sm" /> : <Input {...common} ref={(node) => { ref.current = node; }} className="mt-1" />}
    {problem && <p className="mt-1 text-[11px] text-danger">{problem}</p>}
    <div className="mt-1.5"><FieldChips given={given} catalog={catalog} onInsert={insert} /></div>
    {value.includes("{{") && <p className="mt-1.5 text-[11px] text-muted-foreground">Reads: {readable(value)}</p>}
  </div>;
}

/** Who a Notify or Email step is for: the record's owner, the customer, the publisher or a member. */
function RecipientSelect({ id, label, config, given, members, customer, onChange }: { id: string; label: string; config: Record<string, unknown>; given: string[]; members: Member[]; customer?: boolean; onChange: (config: Record<string, unknown>) => void }) {
  const to = String(config.to ?? "");
  const record = given.includes("deal") ? "deal" : given.includes("lead") ? "lead" : null;
  const problem = !to ? `Choose who ${customer ? "gets the email" : "to tell"}.` : to === "owner" && !record ? "This workflow does not start from a lead or deal, so there is no owner. Choose a person." : to === "customer" && !given.includes("lead") ? "This workflow does not start from a lead or deal, so there is no customer. Choose a person." : null;
  return <div><Label htmlFor={id}>{label}</Label>
    <select id={id} className={`${select} mt-1`} value={to} aria-invalid={Boolean(problem)} onChange={(event) => onChange({ ...config, to: event.target.value, toName: members.find((m) => m.user_id === event.target.value)?.name ?? "" })}>
      <option value="">Choose who</option>
      {customer && given.includes("lead") && <option value="customer">The customer</option>}
      {record && <option value="owner">The {record}&apos;s owner</option>}
      <option value="runner">The person the workflow runs as (you, once you publish)</option>
      {members.length > 0 && <optgroup label="A team member">{members.map((m) => <option key={m.user_id} value={m.user_id}>{m.name}</option>)}</optgroup>}
    </select>
    {problem && <p className="mt-1 text-[11px] text-danger">{problem}</p>}
  </div>;
}

/** Why a webhook address cannot be called, as the server checks it (the server also looks the name up). */
export function webhookProblem(url: string): string | null {
  const value = url.trim();
  if (!value) return "Enter the https address to send to.";
  let parsed: URL;
  try { parsed = new URL(value); } catch { return "This is not a web address."; }
  if (parsed.protocol !== "https:") return "The address must start with https://.";
  if (parsed.username || parsed.password) return "The address must not carry a user name or password.";
  const host = parsed.hostname.toLowerCase().replace(/^\[|\]$/g, "");
  const local = host === "localhost" || /\.(localhost|local|internal|intranet|lan|home|corp|arpa)$/.test(host) || (!host.includes(".") && !host.includes(":"));
  const privateIp = /^(10\.|127\.|0\.|169\.254\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.)/.test(host) || host === "::1" || host.startsWith("fe80:") || host.startsWith("fc") || host.startsWith("fd");
  if (local || privateIp) return "This address is on a private or local network, which Janus never calls.";
  return null;
}

/**
 * Setting up a step in words: where a post goes and what it says, which stage a lead moves to,
 * what an If/else checks, how long a Wait lasts. Only the steps Janus carries out have a form.
 */
export function StepConfigForm({ action, config, trigger, catalog: baseCatalog, workflowId, steps, onChange }: { action: string; config: Record<string, unknown>; trigger: string; catalog?: AutomationCatalog | null; workflowId?: string; steps?: WorkflowStep[]; onChange: (config: Record<string, unknown>) => void }) {
  // What AI steps set ({{ai.temperature}}) reads like one more record: "AI result".
  const catalog = withAiVariables(baseCatalog, steps);
  const channels = useApi<Channel[]>(action === "send_notification" ? "/team/channels" : null);
  const projects = useApi<Project[]>(action === "create_task" ? "/project-records" : null);
  const members = useApi<Member[]>(["assign_chat", "notify_person", "send_email"].includes(action) ? "/members/directory" : null);
  const templates = useApi<EmailTemplate[]>(action === "send_email" ? "/templates?channel=email" : null);
  const sequences = useApi<SequenceListItem[]>(action === "enroll_in_sequence" ? "/sequences" : null);
  const text = React.useRef<HTMLTextAreaElement | HTMLInputElement | null>(null);
  const given = [...givenRecords(trigger, catalog), ...(catalog?.fields.ai ? ["ai"] : [])];
  const set = (key: string, value: unknown) => onChange({ ...config, [key]: value });
  const insert = (key: string, token: string) => {
    const current = String(config[key] ?? "");
    const at = text.current?.selectionStart ?? current.length;
    set(key, current.slice(0, at) + token + current.slice(at));
  };
  const chips = (key: string) => <div className="mt-1.5"><FieldChips given={given} catalog={catalog} onInsert={(token) => insert(key, token)} /></div>;
  const reads = (key: string) => String(config[key] ?? "").includes("{{") && <p className="mt-1.5 text-[11px] text-muted-foreground">Reads: {readable(String(config[key]))}</p>;

  if (action === "condition") return <ConditionForm config={config} given={given} catalog={catalog} onChange={onChange} />;
  if (action.startsWith("ai_")) return <AiStepForm action={action} config={config} given={given} catalog={catalog} onChange={onChange} />;
  if (action === "wait") return <WaitForm config={config} given={given} catalog={catalog} onChange={onChange} />;

  if (action === "send_notification") {
    const joined = (channels.data ?? []).filter((item) => item.kind === "channel" && item.joined && item.name);
    const chosen = String(config.channel ?? "");
    return <div className="grid gap-4">
      <div><Label htmlFor="step-channel">Post in</Label>
        <select id="step-channel" className={`${select} mt-1`} value={chosen} onChange={(event) => set("channel", event.target.value)}>
          <option value="">Choose a channel</option>
          {chosen && !joined.some((item) => item.name === chosen) && <option value={chosen}>#{chosen} (you are not in it)</option>}
          {joined.map((item) => <option key={item.id} value={item.name!}>#{item.name}</option>)}
        </select>
        <p className="mt-1 text-[11px] text-muted-foreground">{channels.loading ? "Loading your channels…" : joined.length ? "Posted as the person who publishes the workflow, in a channel they have joined." : "You have not joined a Team Chat channel yet. Join one in Team Chat first."}</p>
      </div>
      <div><Label htmlFor="step-message">Message</Label>
        <Textarea id="step-message" ref={(node) => { text.current = node; }} value={String(config.message ?? "")} maxLength={2000} onChange={(event) => set("message", event.target.value)} className="mt-1 min-h-24 text-sm" placeholder="New lead: [lead's name] wants [lead's requirement]. Who is calling?" />
        {chips("message")}{reads("message")}
      </div>
    </div>;
  }

  if (action === "create_task") {
    const open = (projects.data ?? []).filter((item) => !["completed", "cancelled", "closed", "archived"].includes(item.status));
    const chosen = String(config.project ?? "");
    return <div className="grid gap-4">
      <div><Label htmlFor="step-project">Add the task to</Label>
        <select id="step-project" className={`${select} mt-1`} value={chosen} onChange={(event) => set("project", event.target.value)}>
          <option value="">Choose a project</option>
          {chosen && !open.some((item) => item.external_key === chosen) && <option value={chosen}>{chosen} (closed or not found)</option>}
          {open.map((item) => <option key={item.external_key} value={item.external_key}>{item.name}</option>)}
        </select>
        {!projects.loading && !open.length && <p className="mt-1 text-[11px] text-muted-foreground">There is no open project. Create one in Projects &amp; Delivery, for example &quot;Sales follow-ups&quot;.</p>}
      </div>
      <div><Label htmlFor="step-title">Task</Label>
        <Input id="step-title" ref={(node) => { text.current = node; }} value={String(config.title ?? "")} maxLength={200} onChange={(event) => set("title", event.target.value)} className="mt-1" placeholder="Call [lead's name] about their enquiry" />
        {chips("title")}
      </div>
      <DueSelect value={config.dueInDays} onChange={(days) => set("dueInDays", days)} />
    </div>;
  }

  if (action === "update_lead_stage") {
    const stages = catalog?.choices.leadStageTargets ?? [];
    return <div className="grid gap-4">
      <div><Label htmlFor="step-stage">Move the lead to</Label>
        <select id="step-stage" className={`${select} mt-1`} value={String(config.stage ?? "")} onChange={(event) => set("stage", event.target.value)}>
          <option value="">Choose a stage</option>
          {stages.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
        </select>
        <p className="mt-1 text-[11px] text-muted-foreground">A lead becomes Converted only when its deal is created (use “Create a deal from the lead”).</p>
      </div>
      {config.stage === "lost" && <div><Label htmlFor="step-lost">Why it was lost</Label>
        <select id="step-lost" className={`${select} mt-1`} value={String(config.lostCategory ?? "other")} onChange={(event) => set("lostCategory", event.target.value)}>
          {(catalog?.choices.lostCategory ?? []).map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
        </select>
      </div>}
    </div>;
  }

  if (action === "assign_owner") {
    const chosen = String(config.ownerId ?? "");
    // Only the people the publisher (whom runs act as) may give leads to: their team, or everyone
    // for owners and admins.
    const people = catalog?.choices.assignableOwners ?? [];
    const outside = chosen && chosen !== "round_robin" && catalog && !people.some((p) => p.value === chosen);
    return <div className="grid gap-4">
      <div><Label htmlFor="step-owner">Assign to</Label>
        <select id="step-owner" className={`${select} mt-1`} value={chosen} onChange={(event) => onChange({ ...config, ownerId: event.target.value, ownerName: event.target.value === "round_robin" ? "" : people.find((p) => p.value === event.target.value)?.label ?? "" })}>
          <option value="">Choose a team member</option>
          <option value="round_robin">Round robin (the CRM&apos;s next person in turn)</option>
          {outside && <option value={chosen}>{String(config.ownerName || "Someone")} (not in your team)</option>}
          {people.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
        </select>
        <p className="mt-1 text-[11px] text-muted-foreground">{!catalog ? "Loading your team…" : chosen === "round_robin" ? "Each lead goes to the next person in the round robin set in the CRM's settings. Runs can give leads only to people in your team." : catalog.you?.wholeCompany ? "The lead becomes theirs, and they are told." : "Only people in your team are listed: runs act as you and can give leads only to them. They are told when a lead becomes theirs."}</p>
        {outside && <p className="mt-1 text-[11px] text-danger">This person is not in your team, so it cannot be published. Choose someone listed, or Round robin.</p>}
      </div>
    </div>;
  }

  if (action === "enroll_in_sequence") {
    const chosen = String(config.sequenceId ?? "");
    const live = (sequences.data ?? []).filter((q) => q.status === "active" || q.status === "paused" || q.id === chosen);
    return <div className="grid gap-4">
      <div><Label htmlFor="step-sequence">Sequence</Label>
        <select id="step-sequence" className={`${select} mt-1`} value={chosen} onChange={(event) => {
          const picked = live.find((q) => q.id === event.target.value);
          onChange({ ...config, sequenceId: event.target.value, sequenceName: picked?.name ?? "" });
        }}>
          <option value="">Choose a sequence</option>
          {live.map((q) => <option key={q.id} value={q.id}>{q.name}{q.status === "paused" ? " (paused)" : ""}</option>)}
        </select>
        <p className="mt-1 text-[11px] text-muted-foreground">
          {sequences.loading ? "Loading your sequences…" : live.length ? "The lead starts at step 1. Someone already in it, unsubscribed or with a closed deal is left out, as when you add them by hand." : "No sequence is on yet. Turn one on in Sequences first."}
        </p>
      </div>
    </div>;
  }

  if (action === "create_activity") {
    const kinds = [["call", "Call"], ["meeting", "Meeting"], ["email", "Email"], ["task", "Task"], ["note", "Note (already done)"]];
    return <div className="grid gap-4">
      <div><Label htmlFor="step-activity-type">Type</Label>
        <select id="step-activity-type" className={`${select} mt-1`} value={String(config.activityType ?? "")} onChange={(event) => set("activityType", event.target.value)}>
          <option value="">Choose a type</option>
          {kinds.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </div>
      <div><Label htmlFor="step-subject">What to do</Label>
        <Input id="step-subject" ref={(node) => { text.current = node; }} value={String(config.subject ?? "")} maxLength={500} onChange={(event) => set("subject", event.target.value)} className="mt-1" placeholder="Call [lead's name] about their enquiry" />
        {chips("subject")}{reads("subject")}
      </div>
      {config.activityType !== "note" && <DueSelect value={config.dueInDays ?? 0} onChange={(days) => set("dueInDays", days)} />}
      <p className="text-[11px] text-muted-foreground">It goes on the lead&apos;s owner&apos;s list (or, with no owner, the list of the person the workflow runs as), with a reminder.</p>
    </div>;
  }

  if (action === "add_tag") {
    return <div><Label htmlFor="step-tag-name">Tag</Label>
      <Input id="step-tag-name" ref={(node) => { text.current = node; }} value={String(config.tagName ?? "")} maxLength={50} onChange={(event) => set("tagName", event.target.value)} className="mt-1" placeholder="Hot lead" />
      <p className="mt-1 text-[11px] text-muted-foreground">The tag is created if it is new, then added to the lead.</p>
    </div>;
  }

  if (action === "create_deal") {
    const stages = (catalog?.choices["deal.stage"] ?? []).filter((item) => !["won", "lost"].includes(item.value));
    return <div className="grid gap-4">
      <div><Label htmlFor="step-deal-name">Deal name</Label>
        <Input id="step-deal-name" ref={(node) => { text.current = node; }} value={String(config.name ?? "")} maxLength={200} onChange={(event) => set("name", event.target.value)} className="mt-1" placeholder="The lead's name" />
        {chips("name")}
      </div>
      <div className="grid grid-cols-2 gap-3">
        <div><Label htmlFor="step-deal-amount">Amount (₹)</Label><Input id="step-deal-amount" inputMode="decimal" value={String(config.amount ?? "")} onChange={(event) => set("amount", event.target.value.replace(/[^0-9.]/g, ""))} className="mt-1" placeholder="0" /></div>
        <div><Label htmlFor="step-deal-stage">Stage</Label>
          <select id="step-deal-stage" className={`${select} mt-1`} value={String(config.stage ?? "")} onChange={(event) => set("stage", event.target.value)}>
            <option value="">First stage</option>
            {stages.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
        </div>
      </div>
      <p className="text-[11px] text-muted-foreground">Converts the lead. The deal goes to the lead&apos;s owner, with the forecast category its stage sets. A lead that already has a deal keeps it.</p>
    </div>;
  }

  if (action === "send_chat_message") {
    const template = String(config.templateName ?? "");
    return <div className="grid gap-4">
      <div><Label htmlFor="step-chat-message">Message</Label>
        <Textarea id="step-chat-message" ref={(node) => { text.current = node; }} value={String(config.message ?? "")} maxLength={2000} onChange={(event) => set("message", event.target.value)} className="mt-1 min-h-24 text-sm" placeholder="Hi [chat's first name], thanks for writing. We reply by 10 AM." />
        {chips("message")}
        <p className="mt-1 text-[11px] text-muted-foreground">On WhatsApp a free message only goes within 24 hours of the customer&apos;s last message; for later, name an approved template below. On email it is sent as a reply.</p>
      </div>
      <div><Label htmlFor="step-chat-template">WhatsApp template (optional)</Label>
        <Input id="step-chat-template" value={template} maxLength={512} onChange={(event) => set("templateName", event.target.value.trim())} className="mt-1" placeholder="order_update" />
        {template && <Input aria-label="Template values" value={Array.isArray(config.parameters) ? (config.parameters as string[]).join(" | ") : ""} onChange={(event) => set("parameters", event.target.value.split("|").map((v) => v.trim()).filter(Boolean))} className="mt-2" placeholder="{{chat.first_name}} | A-17  (values for {{1}}, {{2}} … separated by |)" />}
      </div>
      <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={config.oncePerDay !== false} onChange={(event) => set("oncePerDay", event.target.checked)} /> At most once a day per chat (recommended)</label>
      <p className="text-[11px] text-muted-foreground">Marked as an automatic message in the chat. It does not count as the team&apos;s answer: the customer still waits for a person. Customers who said STOP are never messaged.</p>
    </div>;
  }

  if (action === "assign_chat") {
    return <div><Label htmlFor="step-chat-assign">Give the chat to</Label>
      <select id="step-chat-assign" className={`${select} mt-1`} value={String(config.assignTo ?? "")} onChange={(event) => set("assignTo", event.target.value)}>
        <option value="">Choose</option>
        <option value="round_robin">The next available person (not the current one)</option>
        {(members.data ?? []).map((m) => <option key={m.user_id} value={m.user_id}>{m.name}</option>)}
      </select>
    </div>;
  }

  if (action === "add_chat_note") {
    return <div><Label htmlFor="step-chat-note">Internal note</Label>
      <Textarea id="step-chat-note" ref={(node) => { text.current = node; }} value={String(config.note ?? "")} maxLength={2000} onChange={(event) => set("note", event.target.value)} className="mt-1 min-h-20 text-sm" placeholder="Asked about price: [chat's message]" />
      {chips("note")}
      <p className="mt-1 text-[11px] text-muted-foreground">Only your team sees notes; they are never sent.</p>
    </div>;
  }

  if (action === "tag_chat") {
    return <div><Label htmlFor="step-chat-tag">Tag</Label>
      <Input id="step-chat-tag" value={String(config.tagName ?? "")} maxLength={50} onChange={(event) => set("tagName", event.target.value)} className="mt-1" placeholder="pricing" />
    </div>;
  }

  if (action === "close_chat") {
    return <div><Label htmlFor="step-chat-close">Close it as</Label>
      <select id="step-chat-close" className={`${select} mt-1`} value={String(config.reason ?? "")} onChange={(event) => set("reason", event.target.value)}>
        <option value="">Choose a reason</option>
        {CLOSE_REASONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
      <p className="mt-1 text-[11px] text-muted-foreground">If the customer writes again, the chat reopens by itself.</p>
    </div>;
  }

  if (action === "summarize_chat") {
    return <p className="text-sm text-muted-foreground">Saves a short AI summary of the chat (what they want, what was promised, next step) as an internal note. Uses your company&apos;s AI key from Settings → AI; nothing is sent to the customer.</p>;
  }

  if (action === "notify_person") {
    return <div className="grid gap-4">
      <RecipientSelect id="step-notify-to" label="Tell" config={config} given={given} members={members.data ?? []} onChange={onChange} />
      <TokenText id="step-notify-title" label="What to tell them" value={String(config.title ?? "")} onChange={(value) => set("title", value)} given={given} catalog={catalog} maxLength={200} placeholder="[deal's name] has had no activity for a week" problem={String(config.title ?? "").trim() ? null : "Write what to tell them."} />
      <TokenText id="step-notify-message" label="More detail" optional multiline value={String(config.message ?? "")} onChange={(value) => set("message", value)} given={given} catalog={catalog} maxLength={300} placeholder="Call them today, or move it to Lost." />
      <p className="text-[11px] text-muted-foreground">It shows in their bell and opens the {given.includes("deal") ? "deal" : given.includes("lead") ? "lead" : "workflow's runs"}. They also get a browser notification (or email) when they keep those on in My account → Notifications. A record with no owner tells the person the workflow runs as.</p>
    </div>;
  }

  if (action === "send_email") {
    const toCustomer = config.to === "customer";
    const chosen = String(config.templateId ?? "");
    const list = (templates.data ?? []).filter((t) => t.status !== "archived");
    const picked = list.find((t) => t.id === chosen);
    const written = String(config.subject ?? "").trim() && String(config.body ?? "").trim();
    return <div className="grid gap-4">
      <RecipientSelect id="step-email-to" label="Send to" customer config={config} given={given} members={members.data ?? []} onChange={onChange} />
      <div><Label htmlFor="step-email-template">Email template</Label>
        <select id="step-email-template" className={`${select} mt-1`} value={chosen} onChange={(event) => set("templateId", event.target.value)}>
          <option value="">None: write it below</option>
          {chosen && !picked && <option value={chosen}>The chosen template (archived or not found)</option>}
          {list.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
        </select>
        <p className="mt-1 text-[11px] text-muted-foreground">{templates.loading ? "Loading your email templates…" : list.length ? "Its subject and text are used unless you write your own below. Its variables, like {{contact.first_name}}, are filled in too." : "No email template yet. Make one in Templates, or write the email below."}</p>
      </div>
      <TokenText id="step-email-subject" label="Subject" optional={Boolean(chosen)} value={String(config.subject ?? "")} onChange={(value) => set("subject", value)} given={given} catalog={catalog} maxLength={200} placeholder={picked?.subject || "Your quote from us, [lead's name]"} />
      <TokenText id="step-email-body" label="Email" optional={Boolean(chosen)} multiline value={String(config.body ?? "")} onChange={(value) => set("body", value)} given={given} catalog={catalog} maxLength={5000} placeholder="Hello [lead's name], thanks for your enquiry…" problem={!chosen && !written && config.to ? "Choose an email template, or write the subject and the email." : null} />
      <p className="text-[11px] text-muted-foreground">{toCustomer
        ? "Sent from your connected mailbox (Customer chats), in the customer's chat, with an unsubscribe link. Customers who asked not to be contacted, unsubscribed or whose address bounced are skipped, and the run says so. Outside the live system the email is only printed in the server log, never delivered."
        : "Sent by Janus to their sign-in email, saying which workflow sent it."}</p>
    </div>;
  }

  if (action === "call_webhook") {
    return <WebhookForm config={config} workflowId={workflowId} onChange={onChange} />;
  }

  if (action === "update_deal") {
    const stages = catalog?.choices["deal.stage"] ?? [];
    const people = catalog?.choices.assignableOwners ?? [];
    const closeMode = config.closeDate ? "date" : config.closeInDays !== undefined && config.closeInDays !== "" ? "days" : "";
    const without = (...keys: string[]) => Object.fromEntries(Object.entries(config).filter(([key]) => !keys.includes(key)));
    const nothing = !["stage", "closeInDays", "closeDate", "amount", "ownerId", "nextStep"].some((key) => String(config[key] ?? "").trim());
    const days = Number(config.closeInDays);
    const owner = String(config.ownerId ?? "");
    const outside = owner && catalog && !people.some((p) => p.value === owner);
    return <div className="grid gap-4">
      <div><Label htmlFor="step-deal-stage-to">Stage</Label>
        <select id="step-deal-stage-to" className={`${select} mt-1`} value={String(config.stage ?? "")} onChange={(event) => onChange({ ...without("lostCategory"), stage: event.target.value, ...(event.target.value === "lost" ? { lostCategory: "other" } : {}) })}>
          <option value="">Keep its stage</option>
          {stages.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
        </select>
      </div>
      {config.stage === "lost" && <div><Label htmlFor="step-deal-lost">Why it was lost</Label>
        <select id="step-deal-lost" className={`${select} mt-1`} value={String(config.lostCategory ?? "other")} onChange={(event) => set("lostCategory", event.target.value)}>
          {(catalog?.choices.lostCategory ?? []).map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
        </select>
      </div>}
      <div className="grid gap-3 sm:grid-cols-2">
        <div><Label htmlFor="step-deal-close">Expected close</Label>
          <select id="step-deal-close" className={`${select} mt-1`} value={closeMode} onChange={(event) => onChange(event.target.value === "days" ? { ...without("closeDate"), closeInDays: 7 } : event.target.value === "date" ? { ...without("closeInDays"), closeDate: new Date().toISOString().slice(0, 10) } : without("closeInDays", "closeDate"))}>
            <option value="">Keep its date</option>
            <option value="days">Some days from the run</option>
            <option value="date">A fixed date</option>
          </select>
        </div>
        {closeMode === "days" && <div><Label htmlFor="step-deal-close-days">Days from the run</Label><Input id="step-deal-close-days" type="number" min={0} max={365} inputMode="numeric" value={String(config.closeInDays ?? "")} aria-invalid={!Number.isInteger(days) || days < 0 || days > 365} onChange={(event) => set("closeInDays", event.target.value === "" ? "" : Math.round(Number(event.target.value)))} className="mt-1" />{(!Number.isInteger(days) || days < 0 || days > 365) && <p className="mt-1 text-[11px] text-danger">From 0 to 365 days.</p>}</div>}
        {closeMode === "date" && <div><Label htmlFor="step-deal-close-date">Date</Label><Input id="step-deal-close-date" type="date" value={String(config.closeDate ?? "")} onChange={(event) => set("closeDate", event.target.value)} className="mt-1" /></div>}
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <div><Label htmlFor="step-deal-value">Value (₹)</Label><Input id="step-deal-value" inputMode="decimal" value={String(config.amount ?? "")} placeholder="Keep its value" onChange={(event) => set("amount", event.target.value.replace(/[^0-9.]/g, ""))} className="mt-1" /></div>
        <div><Label htmlFor="step-deal-owner">Owner</Label>
          <select id="step-deal-owner" className={`${select} mt-1`} value={owner} onChange={(event) => onChange({ ...config, ownerId: event.target.value, ownerName: people.find((p) => p.value === event.target.value)?.label ?? "" })}>
            <option value="">Keep its owner</option>
            {outside && <option value={owner}>{String(config.ownerName || "Someone")} (not in your team)</option>}
            {people.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
          </select>
          {outside && <p className="mt-1 text-[11px] text-danger">This person is not in your team, so it cannot be published.</p>}
        </div>
      </div>
      <TokenText id="step-deal-next" label="Next step" optional value={String(config.nextStep ?? "")} onChange={(value) => set("nextStep", value)} given={given} catalog={catalog} maxLength={500} placeholder="Chase [lead's name] for the purchase order" />
      {nothing && <p className="text-[11px] text-danger">Choose at least one thing to change on the deal.</p>}
      <p className="text-[11px] text-muted-foreground">Changed as on the deal screen, as the person the workflow runs as: its history, the pipeline&apos;s stages, follow-ups closed when it is won or lost, and the workflows a stage change starts. A new owner gets the lead and its open follow-ups too, and is told. A deal priced from its lines keeps their total as its value.</p>
    </div>;
  }

  if (action === "approval") {
    const approvers = catalog?.approvers ?? [];
    return <div className="grid gap-2 text-sm text-muted-foreground">
      <p>The run waits here until someone who approves workflows approves it (or turns it down) on the Workflows page. They are told when a run is waiting. Nothing after this step happens before then.</p>
      <p><span className="font-medium text-foreground">Who can approve:</span> {approvers.length ? approvers.join(", ") : "nobody yet. Give someone the “approve” permission in Settings → Roles first."}</p>
      {catalog?.you && !catalog.you.canApprove && <p className="text-[11px]">You cannot approve runs yourself.</p>}
      <p className="text-[11px]">Approving does not change who the run acts as: the steps after it still act as the person who published the workflow.</p>
    </div>;
  }

  return <p className="text-sm text-muted-foreground">Janus does not carry out this step, so a workflow with it cannot be published. Remove it, or switch it off.</p>;
}

/** Where a webhook goes, and the secret its receiver checks signatures with. */
function WebhookForm({ config, workflowId, onChange }: { config: Record<string, unknown>; workflowId?: string; onChange: (config: Record<string, unknown>) => void }) {
  const url = String(config.url ?? "");
  const problem = webhookProblem(url);
  const generation = Number(config.secretGeneration ?? 1) || 1;
  const [secret, setSecret] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const show = async () => {
    if (!workflowId) return;
    setBusy(true);
    try {
      const out = await api<{ secret: string }>(`/business/automations/${workflowId}/webhook-secret?generation=${generation}`);
      setSecret(out.secret);
    } catch (error) { toast.error(message(error)); } finally { setBusy(false); }
  };
  return <div className="grid gap-4">
    <div><Label htmlFor="step-webhook-url">Send to (https address)</Label>
      <Input id="step-webhook-url" type="url" inputMode="url" value={url} maxLength={2000} placeholder="https://erp.example.in/janus/leads" aria-invalid={Boolean(url && problem)} onChange={(event) => onChange({ ...config, url: event.target.value.trim() })} className="mt-1" />
      {url && problem && <p className="mt-1 text-[11px] text-danger">{problem}</p>}
    </div>
    <div className="grid gap-2 border border-border bg-surface-2 p-3 text-xs">
      <p className="font-medium text-foreground">What is sent</p>
      <p className="text-muted-foreground">A POST with JSON: the workflow, the run, and every field of the record (as in the chips, e.g. lead name, deal value). Headers: <code>X-Janus-Signature</code> (sha256 HMAC of <code>X-Janus-Timestamp</code>, a dot and the body, with the secret below) and <code>X-Janus-Delivery</code> (the same on every try, to ignore repeats).</p>
      <p className="text-muted-foreground">It must answer within 10 seconds. A busy or broken answer (HTTP 429 or 5xx, or none) is tried again after 1 and 5 minutes; then the run fails. The HTTP code shows in Runs. Never sent to a private or local network, and redirects are not followed.</p>
      <div className="flex flex-wrap items-center gap-2">
        {secret ? <code className="min-w-0 flex-1 break-all border border-border bg-surface px-2 py-1 text-[11px]">{secret}</code> : <span className="text-muted-foreground">Signing secret {generation > 1 ? `(number ${generation})` : ""}</span>}
        {secret ? <Button type="button" size="sm" variant="secondary" onClick={() => { void navigator.clipboard?.writeText(secret); toast.success("Secret copied."); }}><Copy className="size-3.5" />Copy</Button>
          : <Button type="button" size="sm" variant="secondary" disabled={!workflowId || busy} onClick={() => void show()}><Eye className="size-3.5" />Show secret</Button>}
        <Button type="button" size="sm" variant="ghost" onClick={() => { setSecret(null); onChange({ ...config, secretGeneration: generation + 1 }); }}><RefreshCw className="size-3.5" />Make a new secret</Button>
      </div>
      {generation > 1 && <p className="text-[11px] text-muted-foreground">A new secret is used from the version you publish next; until then runs sign with the old one.</p>}
    </div>
  </div>;
}

function DueSelect({ value, onChange }: { value: unknown; onChange: (days: number) => void }) {
  return <div><Label htmlFor="step-due">Due</Label>
    <select id="step-due" className={`${select} mt-1`} value={String(value ?? 1)} onChange={(event) => onChange(Number(event.target.value))}>
      {[0, 1, 2, 3, 5, 7, 14].map((days) => <option key={days} value={days}>{days === 0 ? "The same day" : days === 1 ? "The next day" : `In ${days} days`}</option>)}
    </select>
  </div>;
}

/** The fields an If/else can check, for the records the trigger gives. */
function checkable(given: string[], catalog?: AutomationCatalog | null) {
  return given.flatMap((record) => (catalog?.fields[record] ?? []).map((field) => ({ ...field, record, path: `${record}.${field.key}`, words: `${(catalog?.records[record] ?? record).replace(/^./, (c) => c.toUpperCase())}: ${field.label}` })));
}

function choicesFor(path: string, field: RecordField | undefined, catalog?: AutomationCatalog | null, members?: Member[]): Choice[] | null {
  if (!field) return null;
  if (field.type === "user") return (members ?? []).map((m) => ({ value: m.user_id, label: m.name }));
  if (field.type !== "choice") return null;
  return catalog?.choices[path] ?? catalog?.choices[path.split(".")[1]] ?? null;
}

/** What an If/else step checks: rules on the run's record, all or any of them. */
export function ConditionForm({ config, given, catalog, onChange }: { config: Record<string, unknown>; given: string[]; catalog?: AutomationCatalog | null; onChange: (config: Record<string, unknown>) => void }) {
  const fields = checkable(given, catalog);
  const rules = (Array.isArray(config.rules) ? config.rules : []) as Rule[];
  const needsMembers = rules.some((rule) => fields.find((f) => f.path === rule.field)?.type === "user");
  const members = useApi<Member[]>(needsMembers ? "/members/directory" : null);
  const setRules = (next: Rule[]) => onChange({ ...config, rules: next });
  const setRule = (index: number, patch: Partial<Rule>) => setRules(rules.map((rule, i) => (i === index ? { ...rule, ...patch } : rule)));
  if (!fields.length) return <p className="text-sm text-muted-foreground">An If/else checks the record a run is about. Choose a trigger that starts from a lead, deal, quote or chat first.</p>;
  return <div className="grid gap-3">
    <div className="flex flex-wrap items-center gap-2 text-sm">Take the <span className="font-semibold text-success">Yes</span> branch when
      <select aria-label="All or any" className="h-8 border border-input bg-surface px-2 text-sm" value={config.match === "any" ? "any" : "all"} onChange={(event) => onChange({ ...config, match: event.target.value })}><option value="all">all of these are true</option><option value="any">any of these is true</option></select>
    </div>
    {rules.map((rule, index) => {
      const field = fields.find((f) => f.path === rule.field);
      const ops = (catalog?.operators ?? []).filter((op) => !field || op.types.includes(field.type));
      const choices = choicesFor(rule.field, field, catalog, members.data);
      const noValue = rule.op === "is_empty" || rule.op === "not_empty";
      return <div key={index} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-2 border border-border bg-surface-2 p-2.5">
        <div className="col-span-2 flex gap-2">
          <select aria-label={`Rule ${index + 1} field`} className={`${select} min-w-0 flex-1`} value={rule.field} onChange={(event) => setRule(index, { field: event.target.value, op: "eq", value: "", valueLabel: undefined })}>
            <option value="">Choose a field</option>
            {fields.map((f) => <option key={f.path} value={f.path}>{f.words}</option>)}
          </select>
          <Button type="button" size="icon" variant="ghost" aria-label={`Remove rule ${index + 1}`} onClick={() => setRules(rules.filter((_, i) => i !== index))}><X className="size-4" /></Button>
        </div>
        <select aria-label={`Rule ${index + 1} comparison`} className={select} value={rule.op} onChange={(event) => setRule(index, { op: event.target.value })}>
          {ops.map((op) => <option key={op.op} value={op.op}>{op.label}</option>)}
        </select>
        {noValue ? <span /> : choices ? <select aria-label={`Rule ${index + 1} value`} className={select} value={String(rule.value ?? "")} onChange={(event) => setRule(index, { value: event.target.value, valueLabel: choices.find((c) => c.value === event.target.value)?.label })}>
          <option value="">Choose</option>
          {choices.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
        </select> : <Input aria-label={`Rule ${index + 1} value`} className="h-9" type={field?.type === "date" ? "date" : "text"} inputMode={field?.type === "money" || field?.type === "number" ? "decimal" : undefined} placeholder={field?.type === "money" ? "Amount in ₹" : "Value"} value={String(rule.value ?? "")} onChange={(event) => setRule(index, { value: event.target.value, valueLabel: undefined })} />}
      </div>;
    })}
    {rules.length < 10 && <Button type="button" size="sm" variant="secondary" className="justify-self-start" onClick={() => setRules([...rules, { field: "", op: "eq", value: "" }])}><Plus className="size-3.5" />Add a rule</Button>}
    <p className="text-[11px] text-muted-foreground">Checked when the run reaches this step, on the record as it is then. Otherwise it takes the <span className="font-medium">No</span> branch. Both branches then carry on with the steps after the If/else.</p>
  </div>;
}

/** How long a Wait step pauses the run: a time, or until a date on the record. */
export function WaitForm({ config, given, catalog, onChange }: { config: Record<string, unknown>; given: string[]; catalog?: AutomationCatalog | null; onChange: (config: Record<string, unknown>) => void }) {
  const dates = (catalog?.waitUntil ?? []).filter((item) => given.includes(item.field.split(".")[0]));
  const until = config.mode === "until";
  return <div className="grid gap-3">
    <div className="flex flex-wrap gap-4 text-sm">
      <label className="flex items-center gap-2"><input type="radio" name="wait-mode" checked={!until} onChange={() => onChange({ mode: "for", amount: 1, unit: "days" })} />For a time</label>
      <label className={`flex items-center gap-2 ${dates.length ? "" : "opacity-50"}`}><input type="radio" name="wait-mode" disabled={!dates.length} checked={until} onChange={() => onChange({ mode: "until", field: dates[0]?.field ?? "", offsetDays: 0, at: "10:00" })} />Until a date on the record</label>
    </div>
    {!until ? <div className="grid grid-cols-2 gap-3">
      <div><Label htmlFor="wait-amount">How long</Label><Input id="wait-amount" type="number" min={1} max={2160} value={String(config.amount ?? "")} onChange={(event) => onChange({ ...config, mode: "for", amount: event.target.value === "" ? "" : Math.max(1, Math.round(Number(event.target.value))) })} className="mt-1" /></div>
      <div><Label htmlFor="wait-unit">Unit</Label><select id="wait-unit" className={`${select} mt-1`} value={String(config.unit ?? "days")} onChange={(event) => onChange({ ...config, mode: "for", unit: event.target.value })}><option value="minutes">minutes</option><option value="hours">hours</option><option value="days">days</option></select></div>
    </div> : <div className="grid gap-3">
      <div><Label htmlFor="wait-field">Until</Label><select id="wait-field" className={`${select} mt-1`} value={String(config.field ?? "")} onChange={(event) => onChange({ ...config, field: event.target.value })}>{dates.map((d) => <option key={d.field} value={d.field}>{catalog?.records[d.field.split(".")[0]] ?? ""}: {d.label}</option>)}</select></div>
      <div className="grid grid-cols-2 gap-3">
        <div><Label htmlFor="wait-offset">Days before (−) or after</Label><Input id="wait-offset" type="number" min={-30} max={30} value={String(config.offsetDays ?? 0)} onChange={(event) => onChange({ ...config, offsetDays: Math.round(Number(event.target.value) || 0) })} className="mt-1" /></div>
        <div><Label htmlFor="wait-at">At (India time)</Label><Input id="wait-at" type="time" value={String(config.at ?? "10:00")} onChange={(event) => onChange({ ...config, at: event.target.value })} className="mt-1" /></div>
      </div>
      <p className="text-[11px] text-muted-foreground">If the record has no such date, or it has passed, the run carries on at once.</p>
    </div>}
    <p className="text-[11px] text-muted-foreground">The run sleeps and carries on by itself; at most 90 days in all. A waiting run can be cancelled from Runs.</p>
  </div>;
}
