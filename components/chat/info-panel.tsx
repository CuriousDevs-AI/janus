"use client";
import { useState } from "react";
import Link from "next/link";
import {
  Building2,
  CalendarClock,
  Handshake,
  PanelRightClose,
  Sparkles,
  ChevronDown,
  ExternalLink,
  Phone,
  Plus,
  Users,
  Tag,
  User2,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { ChatAgent, ConversationTag, LeadDetail, WhatsAppConversation } from "@/lib/api/types";
import { stageLabel } from "@/lib/crm/lead-stages";
import { ActivityForm } from "@/components/crm/activity-form";

/** Stages a chat can move a lead to; converting and losing happen on the lead itself. */
const EDITABLE_STAGES = ["new", "contacted", "qualified"];
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { CustomerAvatar } from "@/components/shared/customer-avatar";
import { Button } from "@/components/ui/button";
import { cn, formatCurrencyINR, formatDateTime } from "@/lib/utils";

const priorityOptions = [
  { value: "normal", label: "Normal" },
  { value: "high", label: "High" },
  { value: "urgent", label: "Urgent" },
] as const;

export function InfoPanel({
  thread,
  onChanged,
  onCollapse,
}: {
  thread: WhatsAppConversation;
  onChanged: () => void;
  /** Hides the panel (the chat gets the width); a slim rail brings it back. */
  onCollapse?: () => void;
}) {
  const session = useSession();
  const canWrite = can(session, "leads:write");
  const me = String(session.user.id);
  const agents = useApi<ChatAgent[]>("/whatsapp/agents");
  const detail = useApi<LeadDetail>(thread.leadId ? `/leads/${thread.leadId}/detail` : null);
  const [taskOpen, setTaskOpen] = useState(false);
  const [openedAt] = useState(() => Date.now());
  const nextTask = (detail.data?.activities ?? [])
    .filter((a) => !a.completedAt)
    .sort((a, b) => (a.dueAt ?? "9999").localeCompare(b.dueAt ?? "9999"))[0];

  async function moveLead(stage: string) {
    try {
      await api("/leads/bulk-stage", {
        method: "POST",
        body: JSON.stringify({ leadIds: [thread.leadId], stage }),
      });
      toast.success(`Lead moved to ${stageLabel(stage)}.`);
      onChanged();
      detail.reload();
    } catch (e) {
      toast.error(message(e));
    }
  }
  const allTags = useApi<ConversationTag[]>("/whatsapp/tags");
  const [tagName, setTagName] = useState("");
  const [showTagInput, setShowTagInput] = useState(false);
  const addable = (agents.data ?? []).filter(
    (a) => a.userId !== thread.assignedUserId && !thread.members.some((m) => m.userId === a.userId),
  );

  const [summary, setSummary] = useState("");
  const [summarising, setSummarising] = useState(false);
  async function summarise() {
    setSummarising(true);
    try {
      setSummary((await api<{ text: string }>(`/whatsapp/conversations/${thread.id}/ai/summary`, { method: "POST" })).text);
    } catch (e) {
      toast.error(message(e));
    } finally {
      setSummarising(false);
    }
  }
  async function saveSummary() {
    try {
      await api(`/whatsapp/conversations/${thread.id}/notes`, {
        method: "POST",
        body: JSON.stringify({ body: `Summary (AI):\n${summary}`.slice(0, 4000), mentions: [] }),
      });
      toast.success("Saved as a note.");
      setSummary("");
      onChanged();
    } catch (e) {
      toast.error(message(e));
    }
  }

  async function addMember(userId: string) {
    try {
      await api(`/whatsapp/conversations/${thread.id}/members`, {
        method: "POST",
        body: JSON.stringify({ userId: Number(userId) }),
      });
      onChanged();
    } catch (e) {
      toast.error(message(e));
    }
  }

  async function removeMember(userId: string) {
    try {
      await api(`/whatsapp/conversations/${thread.id}/members/${userId}`, { method: "DELETE" });
      onChanged();
    } catch (e) {
      toast.error(message(e));
    }
  }

  async function updatePriority(priority: string) {
    try {
      await api(`/whatsapp/conversations/${thread.id}/priority`, {
        method: "PATCH",
        body: JSON.stringify({ priority }),
      });
      onChanged();
    } catch (e) {
      toast.error(message(e));
    }
  }

  async function assign(userId: string | null) {
    try {
      await api(`/whatsapp/conversations/${thread.id}/assign`, {
        method: "PATCH",
        body: JSON.stringify({ userId: userId ? Number(userId) : null }),
      });
      onChanged();
      toast.success(userId ? "Conversation assigned" : "Conversation unassigned");
    } catch (e) {
      toast.error(message(e));
    }
  }


  async function addTag(name: string, color?: string) {
    try {
      await api(`/whatsapp/conversations/${thread.id}/tags`, {
        method: "POST",
        body: JSON.stringify({ name, color: color ?? "#6b7280" }),
      });
      onChanged();
      allTags.reload();
    } catch (e) {
      toast.error(message(e));
    }
  }

  async function removeTag(tagId: string) {
    try {
      await api(`/whatsapp/conversations/${thread.id}/tags/${tagId}`, {
        method: "DELETE",
      });
      onChanged();
    } catch (e) {
      toast.error(message(e));
    }
  }

  const availableTags = (allTags.data ?? []).filter(
    (t) => !thread.tags?.some((ct) => ct.id === t.id),
  );

  return (
    <div className="flex h-full flex-col overflow-y-auto">
      {/* Customer card: one compact row, so the useful parts start higher */}
      <div className="flex items-start gap-2.5 border-b border-border px-3 py-3">
        <CustomerAvatar name={thread.name || thread.phone || thread.email || "Customer"} color="#4169e1" />
        <div className="min-w-0 flex-1">
          <Link
            href={`/customers/${thread.contactId}`}
            className="block truncate text-sm font-semibold hover:text-accent"
            title={thread.name || thread.phone || ""}
          >
            {thread.name || thread.phone || thread.email}
          </Link>
          {thread.company && (
            <p className="flex items-center gap-1 truncate text-[11px] text-muted-foreground">
              <Building2 className="size-3 shrink-0" /> <span className="truncate">{thread.company}</span>
            </p>
          )}
          {thread.username && (
            <p className="truncate text-[11px] text-muted-foreground">@{thread.username} on WhatsApp</p>
          )}
          {(thread.phone || thread.email) && (
            <p className="flex items-center gap-1 truncate text-[11px] text-muted-foreground">
              <Phone className="size-3 shrink-0" /> <span className="truncate">{thread.phone || thread.email}</span>
            </p>
          )}
        </div>
        <div className="flex shrink-0 items-center">
          <Link
            href={`/customers/${thread.contactId}`}
            aria-label="Open the full customer profile"
            title="Full profile"
            className="flex size-7 items-center justify-center text-muted-foreground hover:bg-surface-2 hover:text-accent"
          >
            <ExternalLink className="size-3.5" />
          </Link>
          {onCollapse && (
            <button
              type="button"
              onClick={onCollapse}
              aria-label="Hide customer details"
              title="Hide (more room for the chat)"
              className="flex size-7 items-center justify-center text-muted-foreground hover:bg-surface-2 hover:text-foreground"
            >
              <PanelRightClose className="size-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* Status & Priority */}
      <div className="border-b border-border p-4">
        <div className="flex flex-col gap-3">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-muted-foreground">Lead</span>
            {thread.leadId && canWrite && EDITABLE_STAGES.includes(thread.leadStage ?? "new") ? (
              <div className="relative">
                <select
                  aria-label="Lead stage"
                  value={thread.leadStage ?? "new"}
                  onChange={(e) => void moveLead(e.target.value)}
                  className="appearance-none bg-transparent pr-5 text-xs font-medium focus:outline-none"
                >
                  {EDITABLE_STAGES.map((st) => <option key={st} value={st}>{stageLabel(st)}</option>)}
                </select>
                <ChevronDown className="pointer-events-none absolute right-0 top-0.5 size-3 text-muted-foreground" />
              </div>
            ) : thread.leadId ? (
              <Link href={`/leads/${thread.leadId}`} className="text-xs font-medium hover:text-accent">
                {stageLabel(thread.leadStage ?? "new")}
              </Link>
            ) : (
              <span className="text-xs text-muted-foreground">None</span>
            )}
          </div>
          {thread.leadId && (
            <Link href={`/leads/${thread.leadId}`} className="-mt-1 self-end text-[11px] text-accent hover:underline">
              Open lead <ExternalLink className="inline size-2.5" />
            </Link>
          )}
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-muted-foreground">Lead owner</span>
            <span className="truncate text-xs">{thread.ownerName ?? "Nobody"}</span>
          </div>
          {thread.crmName && (
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-muted-foreground">Workspace</span>
              <span className="truncate text-xs">{thread.crmName}</span>
            </div>
          )}
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-muted-foreground">Priority</span>
            {canWrite ? (
              <div className="relative">
                <select
                  value={thread.priority ?? "normal"}
                  onChange={(e) => updatePriority(e.target.value)}
                  className="appearance-none bg-transparent pr-5 text-xs font-medium focus:outline-none"
                >
                  {priorityOptions.map((p) => (
                    <option key={p.value} value={p.value}>{p.label}</option>
                  ))}
                </select>
                <ChevronDown className="pointer-events-none absolute right-0 top-0.5 size-3 text-muted-foreground" />
              </div>
            ) : (
              <span className="text-xs font-medium">{thread.priority ?? "Normal"}</span>
            )}
          </div>
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-muted-foreground">Consent</span>
            <span className={cn(
              "px-1.5 py-0.5 text-[10px] font-medium",
              thread.doNotContact || thread.optedOut
                ? "bg-warning-muted text-warning"
                : thread.whatsappOptIn
                  ? "bg-success-muted text-success"
                  : "bg-surface-2 text-muted-foreground",
            )}>
              {thread.optedOut ? "Sent STOP" : thread.doNotContact ? "DNC" : thread.whatsappOptIn ? "Opted in" : "No opt-in"}
            </span>
          </div>
        </div>
      </div>

      {/* Deal and next step */}
      {thread.leadId && (
        <div className="flex flex-col gap-3 border-b border-border p-4">
          <div className="flex items-center justify-between gap-2">
            <span className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground"><Handshake className="size-3" /> Deal</span>
            {detail.data?.deal ? (
              <Link href={`/deals/${detail.data.deal.id}`} className="truncate text-xs font-medium hover:text-accent" title={detail.data.deal.name}>
                {formatCurrencyINR(Number(detail.data.deal.amount))} · {stageLabel(detail.data.deal.stage)}
              </Link>
            ) : (
              <span className="text-xs text-muted-foreground">{detail.data ? "No deal yet" : detail.error ? "Not shown to you" : "Loading…"}</span>
            )}
          </div>
          <div className="flex flex-col gap-1">
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground"><CalendarClock className="size-3" /> Next step</span>
              {canWrite && (
                <button type="button" onClick={() => setTaskOpen(true)} className="text-[11px] text-accent">+ Task</button>
              )}
            </div>
            {nextTask ? (
              <Link href={`/activities?open=${nextTask.id}`} className="text-xs hover:text-accent">
                <span className="font-medium">{nextTask.subject}</span>
                {nextTask.dueAt && (
                  <span className={cn("ml-1 text-[11px]", new Date(nextTask.dueAt).getTime() < openedAt ? "text-danger" : "text-muted-foreground")}>
                    · {formatDateTime(nextTask.dueAt)}
                  </span>
                )}
              </Link>
            ) : (
              <p className="text-[11px] text-muted-foreground">Nothing planned. Add a call or task so this lead does not go cold.</p>
            )}
          </div>
          {taskOpen && (
            <ActivityForm
              open={taskOpen}
              onOpenChange={setTaskOpen}
              leadId={thread.leadId}
              dealId={detail.data?.deal?.id ?? null}
              contactId={thread.contactId}
              onSaved={() => detail.reload()}
            />
          )}
        </div>
      )}

      {/* Assignment */}
      <div className="border-b border-border p-4">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-muted-foreground">Assigned to</span>
          {canWrite && agents.data ? (
            <div className="relative">
              <select
                aria-label="Assigned to"
                value={thread.assignedUserId ?? ""}
                onChange={(e) => assign(e.target.value || null)}
                className="max-w-[150px] appearance-none truncate bg-transparent pr-5 text-xs font-medium focus:outline-none"
              >
                <option value="">Unassigned</option>
                {agents.data.map((a) => (
                  <option key={a.userId} value={a.userId}>
                    {a.name}{a.status !== "available" ? ` (${a.status})` : ""} · {a.openChats}
                  </option>
                ))}
              </select>
              <ChevronDown className="pointer-events-none absolute right-0 top-0.5 size-3 text-muted-foreground" />
            </div>
          ) : (
            <span className="flex items-center gap-1.5 text-xs">
              <User2 className="size-3 text-muted-foreground" />
              {thread.assignedUserName || thread.ownerName || "Unassigned"}
            </span>
          )}
        </div>
      </div>

      {/* Tags */}
      <div className="border-b border-border p-4">
        <div className="mb-2 flex items-center justify-between">
          <span className="text-xs font-medium text-muted-foreground">Tags</span>
          {canWrite && (
            <button type="button" onClick={() => setShowTagInput((v) => !v)} className="text-muted-foreground hover:text-foreground">
              <Plus className="size-3" />
            </button>
          )}
        </div>
        <div className="flex flex-wrap gap-1.5">
          {thread.tags?.map((tag) => (
            <span
              key={tag.id}
              className="inline-flex items-center gap-1 bg-surface-2 px-2 py-0.5 text-[11px] font-medium"
              style={{ borderLeft: `3px solid ${tag.color}` }}
            >
              {tag.name}
              {canWrite && (
                <button type="button" onClick={() => removeTag(tag.id)} className="text-muted-foreground hover:text-foreground">
                  <X className="size-2.5" />
                </button>
              )}
            </span>
          ))}
          {(!thread.tags || thread.tags.length === 0) && !showTagInput && (
            <span className="text-[11px] text-muted-foreground">No tags</span>
          )}
        </div>
        {showTagInput && (
          <div className="mt-2 flex flex-col gap-1.5">
            {availableTags.length > 0 && (
              <div className="flex flex-wrap gap-1">
                {availableTags.map((tag) => (
                  <button
                    key={tag.id}
                    type="button"
                    onClick={() => addTag(tag.name, tag.color)}
                    className="bg-surface-2 px-2 py-0.5 text-[11px] hover:bg-accent-muted"
                    style={{ borderLeft: `3px solid ${tag.color}` }}
                  >
                    + {tag.name}
                  </button>
                ))}
              </div>
            )}
            <form
              className="flex gap-1"
              onSubmit={(e) => { e.preventDefault(); if (tagName.trim()) { addTag(tagName.trim()); setTagName(""); setShowTagInput(false); } }}
            >
              <input
                value={tagName}
                onChange={(e) => setTagName(e.target.value)}
                placeholder="New tag…"
                className="min-w-0 flex-1 bg-surface-2 px-2 py-1 text-xs focus:outline-none"
                maxLength={60}
              />
              <Button type="submit" size="sm" variant="ghost" disabled={!tagName.trim()}>
                <Tag className="size-3" />
              </Button>
            </form>
          </div>
        )}
      </div>

      {/* AI summary */}
      <div className="border-b border-border p-4">
        <div className="flex items-center justify-between">
          <span className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground"><Sparkles className="size-3" /> Summary</span>
          <button type="button" disabled={summarising} onClick={() => void summarise()} className="text-[11px] text-accent disabled:opacity-60">
            {summarising ? "Reading the chat…" : summary ? "Again" : "Summarise"}
          </button>
        </div>
        {summary ? (
          <div className="mt-2 flex flex-col gap-2">
            <p className="whitespace-pre-wrap text-xs leading-relaxed">{summary}</p>
            <button type="button" onClick={() => void saveSummary()} className="self-start text-[11px] text-accent">Save as a note</button>
          </div>
        ) : (
          <p className="mt-1 text-[11px] text-muted-foreground">A few lines on what they want and what is next, from your company&apos;s AI. Handy before taking over a chat.</p>
        )}
      </div>

      {/* Collaborators */}
      <div className="flex-1 p-4">
        <div className="mb-2 flex items-center justify-between">
          <span className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
            <Users className="size-3" /> Following
          </span>
          {canWrite && addable.length > 0 && (
            <select
              aria-label="Add a collaborator"
              value=""
              onChange={(e) => e.target.value && void addMember(e.target.value)}
              className="max-w-[130px] bg-transparent text-[11px] text-accent focus:outline-none"
            >
              <option value="">+ Add</option>
              {addable.map((a) => <option key={a.userId} value={a.userId}>{a.name}</option>)}
            </select>
          )}
        </div>
        <div className="flex flex-col gap-1">
          {thread.members.map((m) => (
            <div key={m.userId} className="flex items-center justify-between gap-2 text-xs">
              <span className="truncate">{m.name}{m.userId === me && " (you)"}</span>
              {(canWrite || m.userId === me) && (
                <button
                  type="button"
                  aria-label={m.userId === me ? "Stop following" : `Remove ${m.name}`}
                  onClick={() => void removeMember(m.userId)}
                  className="text-muted-foreground hover:text-foreground"
                >
                  <X className="size-3" />
                </button>
              )}
            </div>
          ))}
          {thread.members.length === 0 && (
            <p className="text-[11px] text-muted-foreground">
              Nobody else yet. Add a teammate, or @mention them in a note; they will see the chat and its notes.
            </p>
          )}
          {!thread.members.some((m) => m.userId === me) && thread.assignedUserId !== me && (
            <button type="button" onClick={() => void addMember(me)} className="mt-1 self-start text-[11px] text-accent">
              Follow this chat
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
