"use client";

import * as React from "react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { useApi } from "@/lib/api/use-api";

type Channel = { id: string; kind: string; name: string | null; joined: boolean };
type Project = { external_key: string; name: string; status: string };
type Member = { id: string; name: string; role: string };

/** The fields each trigger gives its steps, as {{record.field}}, with their names in words. */
const recordFields: Record<string, { record: string; fields: [string, string][] }> = {
  lead_created: { record: "lead", fields: [["name", "Name"], ["company", "Company"], ["requirement", "What they want"], ["source", "Where they came from"], ["stage", "Stage"]] },
  ticket_created: { record: "ticket", fields: [["number", "Ticket number"], ["subject", "Subject"], ["priority", "Priority"], ["status", "Status"]] },
  spend_requested: { record: "spend", fields: [["number", "Request number"], ["amount", "Amount"], ["purpose", "Purpose"], ["requested_by", "Raised by"], ["budget_line", "Budget line"]] },
  credit_note_raised: { record: "credit_note", fields: [["kind", "Credit note or write-off"], ["number", "Number"], ["amount", "Amount"], ["reason", "Reason"], ["invoice", "Invoice"], ["customer", "Customer"]] },
};
/** What a chat gives its steps: {{chat.first_name}}, {{chat.message}} … (and the chat's lead). */
const chatFields: [string, string][] = [["first_name", "First name"], ["name", "Name"], ["message", "Their message"], ["company", "Company"], ["phone", "Phone"], ["email", "Email"], ["subject", "Email subject"], ["number", "Number or inbox"], ["assignee", "Who has the chat"], ["reason", "Why it closed"]];
export const CHAT_TRIGGERS = ["chat_started", "chat_message", "chat_overdue", "chat_closed", "chat_opted_out"];
for (const t of CHAT_TRIGGERS) recordFields[t] = { record: "chat", fields: chatFields };
const CLOSE_REASONS: [string, string][] = [["resolved", "Resolved"], ["deal_won", "Deal won"], ["deal_lost", "Deal lost"], ["no_response", "No response"], ["spam", "Spam"], ["duplicate", "Duplicate"], ["other", "Other"]];
const select = "h-9 w-full rounded-md border border-input bg-surface px-3 text-sm";

/** Text with the record's fields shown as [Lead's name] instead of {{lead.name}}. */
export function readable(text: string) {
  return text.replace(/\{\{\s*([a-z_]+)\.([a-z_]+)\s*\}\}/g, (_, record: string, field: string) => `[${record.replaceAll("_", " ")}'s ${field.replaceAll("_", " ")}]`);
}

function FieldChips({ trigger, editing, onInsert }: { trigger: string; editing: boolean; onInsert: (token: string) => void }) {
  const given = recordFields[trigger];
  const chips: [string, string][] = [...(given ? given.fields.map(([field, label]): [string, string] => [`{{${given.record}.${field}}}`, label]) : []), ["{{workflow.name}}", "Workflow name"]];
  return <div className="flex flex-wrap gap-1">{chips.map(([token, label]) => <button key={token} type="button" disabled={!editing} onClick={() => onInsert(token)} className="rounded-full border border-border bg-surface-2 px-2 py-0.5 text-[11px] hover:border-accent-border hover:text-accent disabled:opacity-50">+ {label}</button>)}</div>;
}

/**
 * Setting up a step in words: where a post goes and what it says, or which project a task goes to,
 * its title and when it is due. Only the steps Janus carries out have a form.
 */
export function StepConfigForm({ action, config, trigger, editing, onChange }: { action: string; config: Record<string, unknown>; trigger: string; editing: boolean; onChange: (config: Record<string, unknown>) => void }) {
  const channels = useApi<Channel[]>(action === "send_notification" ? "/team/channels" : null);
  const projects = useApi<Project[]>(action === "create_task" ? "/project-records" : null);
  const members = useApi<Member[]>(action === "assign_owner" || action === "assign_chat" ? "/members/directory" : null);
  const text = React.useRef<HTMLTextAreaElement | HTMLInputElement | null>(null);
  const set = (key: string, value: unknown) => onChange({ ...config, [key]: value });
  const insert = (key: string, token: string) => {
    const current = String(config[key] ?? "");
    const at = text.current?.selectionStart ?? current.length;
    set(key, current.slice(0, at) + token + current.slice(at));
  };

  if (action === "send_notification") {
    const joined = (channels.data ?? []).filter((item) => item.kind === "channel" && item.joined && item.name);
    const chosen = String(config.channel ?? "");
    return <div className="grid gap-4">
      <div><Label htmlFor="step-channel">Post in</Label>
        <select id="step-channel" disabled={!editing} className={`${select} mt-1`} value={chosen} onChange={(event) => set("channel", event.target.value)}>
          <option value="">Choose a channel</option>
          {chosen && !joined.some((item) => item.name === chosen) && <option value={chosen}>#{chosen} (you are not in it)</option>}
          {joined.map((item) => <option key={item.id} value={item.name!}>#{item.name}</option>)}
        </select>
        <p className="mt-1 text-[11px] text-muted-foreground">{channels.loading ? "Loading your channels…" : joined.length ? "Posted as the person who switched the workflow on, in a channel they have joined." : "You have not joined a Team Chat channel yet. Join one in Team Chat first."}</p>
      </div>
      <div><Label htmlFor="step-message">Message</Label>
        <Textarea id="step-message" ref={(node) => { text.current = node; }} disabled={!editing} value={String(config.message ?? "")} maxLength={2000} onChange={(event) => set("message", event.target.value)} className="mt-1 min-h-24 text-sm" placeholder="New lead: [lead's name] wants [lead's what they want]. Who is calling?" />
        <div className="mt-1.5"><FieldChips trigger={trigger} editing={editing} onInsert={(token) => insert("message", token)} /></div>
        {String(config.message ?? "").includes("{{") && <p className="mt-1.5 text-[11px] text-muted-foreground">Reads: {readable(String(config.message))}</p>}
      </div>
    </div>;
  }

  if (action === "create_task") {
    const open = (projects.data ?? []).filter((item) => !["completed", "cancelled", "closed", "archived"].includes(item.status));
    const chosen = String(config.project ?? "");
    return <div className="grid gap-4">
      <div><Label htmlFor="step-project">Add the task to</Label>
        <select id="step-project" disabled={!editing} className={`${select} mt-1`} value={chosen} onChange={(event) => set("project", event.target.value)}>
          <option value="">Choose a project</option>
          {chosen && !open.some((item) => item.external_key === chosen) && <option value={chosen}>{chosen} (closed or not found)</option>}
          {open.map((item) => <option key={item.external_key} value={item.external_key}>{item.name}</option>)}
        </select>
        {!projects.loading && !open.length && <p className="mt-1 text-[11px] text-muted-foreground">There is no open project. Create one in Projects &amp; Delivery, for example &quot;Sales follow-ups&quot;.</p>}
      </div>
      <div><Label htmlFor="step-title">Task</Label>
        <Input id="step-title" ref={(node) => { text.current = node; }} disabled={!editing} value={String(config.title ?? "")} maxLength={200} onChange={(event) => set("title", event.target.value)} className="mt-1" placeholder="Call [lead's name] about their enquiry" />
        <div className="mt-1.5"><FieldChips trigger={trigger} editing={editing} onInsert={(token) => insert("title", token)} /></div>
      </div>
      <div><Label htmlFor="step-due">Due</Label>
        <select id="step-due" disabled={!editing} className={`${select} mt-1`} value={String(config.dueInDays ?? 1)} onChange={(event) => set("dueInDays", Number(event.target.value))}>
          {[0, 1, 2, 3, 5, 7, 14].map((days) => <option key={days} value={days}>{days === 0 ? "The same day" : days === 1 ? "The next day" : `In ${days} days`}</option>)}
        </select>
      </div>
    </div>;
  }

  if (action === "update_lead_stage") {
    const stages = ["new", "contacted", "qualified", "proposal", "negotiation", "won", "lost"];
    return <div className="grid gap-4">
      <div><Label htmlFor="step-stage">Move the lead to</Label>
        <select id="step-stage" disabled={!editing} className={`${select} mt-1`} value={String(config.stage ?? "")} onChange={(event) => set("stage", event.target.value)}>
          <option value="">Choose a stage</option>
          {stages.map((s) => <option key={s} value={s}>{s.charAt(0).toUpperCase() + s.slice(1)}</option>)}
        </select>
        <p className="mt-1 text-[11px] text-muted-foreground">The lead moves to this pipeline stage when the workflow runs.</p>
      </div>
    </div>;
  }

  if (action === "assign_owner") {
    const chosen = String(config.ownerId ?? "");
    return <div className="grid gap-4">
      <div><Label htmlFor="step-owner">Assign to</Label>
        <select id="step-owner" disabled={!editing} className={`${select} mt-1`} value={chosen} onChange={(event) => set("ownerId", event.target.value)}>
          <option value="">Choose a team member</option>
          {(members.data ?? []).map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
        </select>
        <p className="mt-1 text-[11px] text-muted-foreground">{members.loading ? "Loading your team…" : "The lead is assigned to this person when the workflow runs."}</p>
      </div>
    </div>;
  }

  if (action === "create_activity") {
    const kinds = [["call", "Call"], ["meeting", "Meeting"], ["email", "Email"], ["task", "Task"], ["note", "Note"]];
    return <div className="grid gap-4">
      <div><Label htmlFor="step-activity-type">Activity type</Label>
        <select id="step-activity-type" disabled={!editing} className={`${select} mt-1`} value={String(config.activityType ?? "")} onChange={(event) => set("activityType", event.target.value)}>
          <option value="">Choose a type</option>
          {kinds.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </div>
      <div><Label htmlFor="step-subject">Subject</Label>
        <Input id="step-subject" ref={(node) => { text.current = node; }} disabled={!editing} value={String(config.subject ?? "")} maxLength={500} onChange={(event) => set("subject", event.target.value)} className="mt-1" placeholder="Follow up with [lead's name]" />
        <div className="mt-1.5"><FieldChips trigger={trigger} editing={editing} onInsert={(token) => insert("subject", token)} /></div>
        {String(config.subject ?? "").includes("{{") && <p className="mt-1.5 text-[11px] text-muted-foreground">Reads: {readable(String(config.subject))}</p>}
      </div>
    </div>;
  }

  if (action === "add_tag") {
    return <div className="grid gap-4">
      <div><Label htmlFor="step-tag-name">Tag name</Label>
        <Input id="step-tag-name" ref={(node) => { text.current = node; }} disabled={!editing} value={String(config.tagName ?? "")} maxLength={50} onChange={(event) => set("tagName", event.target.value)} className="mt-1" placeholder="Hot lead" />
        <div className="mt-1.5"><FieldChips trigger={trigger} editing={editing} onInsert={(token) => insert("tagName", token)} /></div>
        <p className="mt-1 text-[11px] text-muted-foreground">The tag is created if it does not exist yet, then applied to the lead.</p>
      </div>
    </div>;
  }

  if (action === "create_deal") {
    return <div className="grid gap-4">
      <p className="text-sm text-muted-foreground">Creates a deal from the lead and converts it. The deal takes the lead&apos;s name and starts at ₹0 in the &quot;New&quot; stage. If the lead already has a deal, nothing changes.</p>
    </div>;
  }

  if (action === "send_chat_message") {
    const template = String(config.templateName ?? "");
    return <div className="grid gap-4">
      <div><Label htmlFor="step-chat-message">Message</Label>
        <Textarea id="step-chat-message" ref={(node) => { text.current = node; }} disabled={!editing} value={String(config.message ?? "")} maxLength={2000} onChange={(event) => set("message", event.target.value)} className="mt-1 min-h-24 text-sm" placeholder="Hi [chat's first name], thanks for writing. We reply by 10 AM." />
        <div className="mt-1.5"><FieldChips trigger={trigger} editing={editing} onInsert={(token) => insert("message", token)} /></div>
        <p className="mt-1 text-[11px] text-muted-foreground">On WhatsApp a free message only goes within 24 hours of the customer&apos;s last message; for later, name an approved template below. On email it is sent as a reply.</p>
      </div>
      <div><Label htmlFor="step-chat-template">WhatsApp template (optional)</Label>
        <Input id="step-chat-template" disabled={!editing} value={template} maxLength={512} onChange={(event) => set("templateName", event.target.value.trim())} className="mt-1" placeholder="order_update" />
        {template && <Input aria-label="Template values" disabled={!editing} value={Array.isArray(config.parameters) ? (config.parameters as string[]).join(" | ") : ""} onChange={(event) => set("parameters", event.target.value.split("|").map((v) => v.trim()).filter(Boolean))} className="mt-2" placeholder="{{chat.first_name}} | A-17  (values for {{1}}, {{2}} … separated by |)" />}
      </div>
      <label className="flex items-center gap-2 text-xs"><input type="checkbox" disabled={!editing} checked={config.oncePerDay !== false} onChange={(event) => set("oncePerDay", event.target.checked)} /> At most once a day per chat (recommended)</label>
      <p className="text-[11px] text-muted-foreground">Marked as an automatic message in the chat. It does not count as the team&apos;s answer: the customer still waits for a person.</p>
    </div>;
  }

  if (action === "assign_chat") {
    return <div className="grid gap-4">
      <div><Label htmlFor="step-chat-assign">Give the chat to</Label>
        <select id="step-chat-assign" disabled={!editing} className={`${select} mt-1`} value={String(config.assignTo ?? "")} onChange={(event) => set("assignTo", event.target.value)}>
          <option value="">Choose</option>
          <option value="round_robin">The next available person (not the current one)</option>
          {(members.data ?? []).map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
        </select>
      </div>
    </div>;
  }

  if (action === "add_chat_note") {
    return <div className="grid gap-4">
      <div><Label htmlFor="step-chat-note">Internal note</Label>
        <Textarea id="step-chat-note" ref={(node) => { text.current = node; }} disabled={!editing} value={String(config.note ?? "")} maxLength={2000} onChange={(event) => set("note", event.target.value)} className="mt-1 min-h-20 text-sm" placeholder="Asked about price: [chat's message]" />
        <div className="mt-1.5"><FieldChips trigger={trigger} editing={editing} onInsert={(token) => insert("note", token)} /></div>
        <p className="mt-1 text-[11px] text-muted-foreground">Only your team sees notes; they are never sent.</p>
      </div>
    </div>;
  }

  if (action === "tag_chat") {
    return <div><Label htmlFor="step-chat-tag">Tag</Label>
      <Input id="step-chat-tag" disabled={!editing} value={String(config.tagName ?? "")} maxLength={50} onChange={(event) => set("tagName", event.target.value)} className="mt-1" placeholder="pricing" />
    </div>;
  }

  if (action === "close_chat") {
    return <div><Label htmlFor="step-chat-close">Close it as</Label>
      <select id="step-chat-close" disabled={!editing} className={`${select} mt-1`} value={String(config.reason ?? "")} onChange={(event) => set("reason", event.target.value)}>
        <option value="">Choose a reason</option>
        {CLOSE_REASONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
      <p className="mt-1 text-[11px] text-muted-foreground">If the customer writes again, the chat reopens by itself.</p>
    </div>;
  }

  if (action === "summarize_chat") {
    return <p className="text-sm text-muted-foreground">Saves a short AI summary of the chat (what they want, what was promised, next step) as an internal note. Uses your company&apos;s AI key from Settings → AI; nothing is sent to the customer.</p>;
  }

  if (["approval", "request_approval", "require_approval"].includes(action)) {
    return <p className="text-sm text-muted-foreground">The run waits here until someone who approves workflows approves it on the Workflows page. Nothing after this step happens before then.</p>;
  }

  return <p className="text-sm text-muted-foreground">Janus does not carry out this step yet, so a workflow with it is refused rather than run. Use a Team Chat post or a project task instead.</p>;
}
