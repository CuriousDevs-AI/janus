"use client";
import { useState } from "react";
import Link from "next/link";
import {
  Building2,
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
import type { ChatAgent, ConversationTag, WhatsAppConversation } from "@/lib/api/types";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { CustomerAvatar } from "@/components/shared/customer-avatar";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const priorityOptions = [
  { value: "normal", label: "Normal" },
  { value: "high", label: "High" },
  { value: "urgent", label: "Urgent" },
] as const;

export function InfoPanel({
  thread,
  onChanged,
}: {
  thread: WhatsAppConversation;
  onChanged: () => void;
}) {
  const session = useSession();
  const canWrite = can(session, "leads:write");
  const me = String(session.user.id);
  const agents = useApi<ChatAgent[]>("/whatsapp/agents");
  const allTags = useApi<ConversationTag[]>("/whatsapp/tags");
  const [tagName, setTagName] = useState("");
  const [showTagInput, setShowTagInput] = useState(false);
  const addable = (agents.data ?? []).filter(
    (a) => a.userId !== thread.assignedUserId && !thread.members.some((m) => m.userId === a.userId),
  );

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
      {/* Customer card */}
      <div className="border-b border-border p-4">
        <div className="flex flex-col items-center gap-2 text-center">
          <CustomerAvatar
            name={thread.name || thread.phone || "Customer"}
            color="#4169e1"
            size="lg"
          />
          <div>
            <Link
              href={`/customers/${thread.contactId}`}
              className="text-sm font-semibold hover:text-accent"
            >
              {thread.name || thread.phone}
            </Link>
            {thread.company && (
              <p className="mt-0.5 flex items-center justify-center gap-1 text-xs text-muted-foreground">
                <Building2 className="size-3" />
                {thread.company}
              </p>
            )}
            {thread.phone && (
              <p className="mt-0.5 flex items-center justify-center gap-1 text-xs text-muted-foreground">
                <Phone className="size-3" />
                {thread.phone}
              </p>
            )}
          </div>
          <Link
            href={`/customers/${thread.contactId}`}
            className="inline-flex items-center gap-1 text-[11px] text-accent hover:underline"
          >
            View full profile <ExternalLink className="size-2.5" />
          </Link>
        </div>
      </div>

      {/* Status & Priority */}
      <div className="border-b border-border p-4">
        <div className="flex flex-col gap-3">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-muted-foreground">Lead</span>
            {thread.leadId ? (
              <Link href={`/leads/${thread.leadId}`} className="text-xs font-medium capitalize hover:text-accent">
                {(thread.leadStage ?? "new").replaceAll("_", " ")}
              </Link>
            ) : (
              <span className="text-xs text-muted-foreground">None</span>
            )}
          </div>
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
