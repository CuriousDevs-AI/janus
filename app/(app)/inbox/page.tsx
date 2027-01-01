"use client";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { mayOpenPlugins } from "@/lib/access";
import { can } from "@/lib/permissions";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import {
  AlarmClock,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  Info,
  List,
  Loader2,
  Mail,
  Maximize2,
  MessageCircle,
  PanelRightOpen,
  Paperclip,
  Minimize2,
  Phone,
  RotateCcw,
  Send,
  Sparkles,
  StickyNote,
  UserPlus,
  X,
  Zap,
} from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { ChatSuggestion, KnowledgeCitation } from "@/lib/api/knowledge-types";
import { SuggestionBasis } from "@/components/knowledge/knowledge-ui";
import {
  CLOSE_REASONS,
  type AgentState,
  type AgentStatus,
  type ChatAgent,
  type ChatMediaFile,
  type ChatUsage,
  type ChatView,
  type ChatViewCounts,
  type CloseReason,
  type QuickReply,
  type WhatsAppConnection,
  type WhatsAppConversation,
  type WhatsAppMessage,
  type WhatsAppTemplate,
} from "@/lib/api/types";
import { useChatEvents, type ChatEvent } from "@/lib/chat/chat-stream";
import { VARIABLE_LABELS, fillVariables, windowLeft } from "@/lib/chat/chat-words";
import { QuickRepliesManager } from "@/components/chat/quick-replies-manager";
import { istDay, istToIso, istWeekday } from "@/lib/today";
import { useCollapsed } from "@/lib/hooks/use-collapsed";
import { ChatLine, isInternal } from "@/components/chat/chat-line";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useSession } from "@/components/auth/session-provider";
import { CustomerAvatar } from "@/components/shared/customer-avatar";
import { SearchInput } from "@/components/shared/search-input";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import { selectClass } from "@/components/lead-sources/connection-form";
import { cn, formatDateTime } from "@/lib/utils";
import { CustomerCallButton, callSummary, type CustomerCall } from "@/components/calls/customer-call";
import { MessageBubble } from "@/components/chat/message-bubble";
import { InfoPanel } from "@/components/chat/info-panel";
import { NewChatButton } from "@/components/chat/new-chat";
import { formatDate, formatNumber } from "@/lib/format";

type TimelineItem = {
  id: string;
  channel: "whatsapp" | "email" | "call";
  direction: "inbound" | "outbound" | "internal";
  title: string;
  body: string;
  status?: string;
  createdAt: string;
};

const statusColors: Record<string, string> = {
  open: "bg-success",
  pending: "bg-warning",
  snoozed: "bg-accent",
  closed: "bg-muted-foreground/50",
};

export default function InboxPage() {
  return (
    <Suspense fallback={<div className="flex h-64 items-center justify-center"><Loader2 className="size-5 animate-spin text-muted-foreground" /></div>}>
      <Inbox />
    </Suspense>
  );
}

const VIEWS: { value: ChatView; label: string }[] = [
  { value: "overdue", label: "Overdue" },
  { value: "mine", label: "Mine" },
  { value: "unassigned", label: "Unassigned" },
  { value: "collaborating", label: "Following" },
  { value: "mentions", label: "Mentions" },
  { value: "snoozed", label: "Snoozed" },
  { value: "closed", label: "Closed" },
  { value: "all", label: "All open" },
];

function Inbox() {
  const router = useRouter();
  const selected = useSearchParams().get("c");
  const [before, setBefore] = useState("0");
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [fullscreen, setFullscreen] = useState(false);
  const [view, setView] = useState<ChatView>("mine");
  // The customer panel: hidden or shown, remembered (hide it for a wider conversation).
  const [infoHidden, toggleInfo] = useCollapsed("janus.chat.customer.hidden", false);
  const showInfo = !infoHidden;
  // Search runs on the server over every chat, a moment after typing stops.
  useEffect(() => {
    const timer = setTimeout(() => { setSearch(query.trim()); setBefore("0"); }, 300);
    return () => clearTimeout(timer);
  }, [query]);
  const canStart = can(useSession(), "leads:write");
  const numbers = useApi<WhatsAppConnection[]>("/whatsapp/numbers");
  const manyNumbers = (numbers.data?.length ?? 0) > 1;
  const [numberId, setNumberId] = useState("");
  const list = useApi<WhatsAppConversation[]>(
    `/whatsapp/conversations?limit=50&before_id=${before}&view=${view}${search ? `&q=${encodeURIComponent(search)}` : ""}${numberId ? `&number_id=${numberId}` : ""}`,
  );
  const counts = useApi<ChatViewCounts>("/whatsapp/views");
  const reloadList = list.reload;
  const reloadCounts = counts.reload;
  const reload = useCallback(() => { reloadList(); reloadCounts(); }, [reloadList, reloadCounts]);

  // Live: a change to any chat reloads the list once (bursts are gathered), and the open chat.
  const [ticks, setTicks] = useState<Record<string, number>>({});
  const pending = useRef<number | undefined>(undefined);
  const changed = useRef(new Set<string>());
  useChatEvents(useCallback((events: ChatEvent[]) => {
    for (const e of events) changed.current.add(e.conversationId);
    window.clearTimeout(pending.current);
    pending.current = window.setTimeout(() => {
      const ids = [...changed.current];
      changed.current.clear();
      reload();
      setTicks((t) => {
        const next = { ...t };
        for (const id of ids) next[id] = (next[id] ?? 0) + 1;
        return next;
      });
    }, 250);
  }, [reload]));

  const rows = useMemo(() => list.data ?? [], [list.data]);

  // Keyboard: / search, j/k next and previous chat, r reply, n note, a take, e close, ? help.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const el = e.target as HTMLElement | null;
      if (el && (el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName))) return;
      if (document.querySelector("[role=dialog], [role=menu]")) return;
      const at = rows.findIndex((c) => c.id === selected);
      const go = (i: number) => {
        const next = rows[Math.max(0, Math.min(rows.length - 1, i))];
        if (next) router.replace(`/inbox?c=${next.id}`, { scroll: false });
      };
      const send = (name: string, detail?: string) => window.dispatchEvent(new CustomEvent(name, { detail }));
      switch (e.key) {
        case "/":
          e.preventDefault();
          document.querySelector<HTMLInputElement>("[data-chat-search] input")?.focus();
          break;
        case "j": go(at + 1); break;
        case "k": go(at < 0 ? 0 : at - 1); break;
        case "r": e.preventDefault(); send("janus:chat-compose", "reply"); break;
        case "n": e.preventDefault(); send("janus:chat-compose", "note"); break;
        case "a": send("janus:chat-take"); break;
        case "e": send("janus:chat-close"); break;
        case "?":
          toast("Chat shortcuts", {
            description: "/ search · j / k next or previous chat · r reply · n note · a take the chat · e close · in a reply, / for quick replies",
            duration: 8000,
          });
          break;
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [rows, selected, router]);

  const markRead = useCallback(async (id: string) => {
    try {
      await api(`/whatsapp/conversations/${id}/read`, { method: "POST" });
    } catch {
      // silent — not critical
    }
  }, []);

  return (
    <div className={cn("inbox-shell flex h-full min-h-0", fullscreen && "fixed inset-0 z-50 bg-surface")}>
      {/* ── Panel A: Conversation sidebar ── */}
      <aside
        className={cn(
          "h-full w-full flex-col border-r border-border bg-surface md:flex md:w-[300px] md:shrink-0 lg:w-[320px]",
          selected ? "hidden" : "flex",
        )}
      >
        <div className="flex flex-col gap-2 border-b border-border p-3">
          <div className="flex items-center justify-between gap-2">
            <h1 className="text-sm font-semibold">Chats</h1>
            <div className="flex items-center gap-1">
              <AgentStatusToggle />
              {canStart && <NewChatButton onStarted={reload} />}
              <Button variant="ghost" size="icon" aria-label={fullscreen ? "Exit full screen" : "Full screen"} onClick={() => setFullscreen((v) => !v)}>
                {fullscreen ? <Minimize2 className="size-3.5" /> : <Maximize2 className="size-3.5" />}
              </Button>
            </div>
          </div>
          <div data-chat-search>
            <SearchInput value={query} onChange={setQuery} placeholder="Search name, phone or company… ( / )" />
          </div>
          {manyNumbers && (
            <select
              aria-label="Number"
              value={numberId}
              onChange={(e) => { setNumberId(e.target.value); setBefore("0"); }}
              className={cn(selectClass, "h-8 text-xs")}
            >
              <option value="">All numbers</option>
              {numbers.data!.map((n) => (
                <option key={n.id} value={n.id}>{n.label || n.displayPhone} · {n.providerLabel}</option>
              ))}
            </select>
          )}
          <div className="flex flex-wrap gap-1" role="tablist" aria-label="Chat views">
            {VIEWS.filter((v) => v.value !== "overdue" || (counts.data?.overdue ?? 0) > 0 || view === "overdue").map((v) => {
              const n = counts.data?.[v.value];
              return (
                <button
                  key={v.value}
                  type="button"
                  role="tab"
                  aria-selected={view === v.value}
                  className={cn(
                    "inline-flex items-center gap-1 border px-2 py-1 text-[11px] font-medium",
                    view === v.value
                      ? "border-accent bg-accent-muted text-foreground"
                      : v.value === "overdue"
                        ? "border-danger/40 text-danger"
                        : "border-border text-muted-foreground hover:text-foreground",
                  )}
                  onClick={() => { setView(v.value); setBefore("0"); }}
                >
                  {v.label}
                  {n !== undefined && n > 0 && (
                    <span className={cn("tabular-nums", view === v.value ? "text-accent" : "")}>{n}</span>
                  )}
                </button>
              );
            })}
          </div>
        </div>
        <div className="flex-1 overflow-y-auto">
          {list.loading && !list.data && (
            <p role="status" className="p-3 text-sm">Loading conversations…</p>
          )}
          {list.error && (
            <p role="alert" className="p-3 text-sm text-danger">{list.error}</p>
          )}
          {!list.loading && !list.error && rows.length === 0 && (
            <div className="flex flex-col gap-2 p-4 text-sm">
              {search ? (
                <p className="text-muted-foreground">No chats match “{search}”.</p>
              ) : (counts.data?.all ?? 0) + (counts.data?.closed ?? 0) > 0 ? (
                <>
                  <p className="text-muted-foreground">{EMPTY_VIEW[view]}</p>
                  {view !== "all" && (
                    <button type="button" onClick={() => setView("all")} className="self-start text-xs text-accent">
                      See all open chats →
                    </button>
                  )}
                </>
              ) : (
                <>
                  <p>No conversations yet</p>
                  <p className="text-xs text-muted-foreground">
                    When a customer messages on WhatsApp or you open a chat from a lead, conversations appear here.
                  </p>
                  <Link className="text-xs text-accent" href="/leads">Open leads →</Link>
                  <Link className="text-xs text-accent" href="/lead-sources">Connect a source →</Link>
                </>
              )}
            </div>
          )}
          {rows.map((c) => {
            const unread = c.unreadCount ?? 0;
            const statusDot = statusColors[c.status ?? "open"] ?? "bg-muted-foreground";
            return (
              <button
                key={c.id}
                onClick={() => {
                  router.replace(`/inbox?c=${c.id}`, { scroll: false });
                  if (unread > 0) markRead(c.id);
                }}
                className={cn(
                  "flex w-full items-start gap-2.5 border-b border-border/60 px-3 py-2.5 text-left",
                  selected === c.id ? "bg-accent-muted" : "hover:bg-surface-2",
                )}
              >
                <div className="relative">
                  <CustomerAvatar name={c.name || c.phone || "Customer"} color="#4169e1" />
                  <span className={cn("absolute -bottom-0.5 -right-0.5 size-2.5 border-2 border-surface", statusDot)} title={c.status ?? "open"} />
                </div>
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-1.5">
                    {c.channel === "email" && <Mail className="size-3 shrink-0 text-info" aria-label="Email" />}
                    {(c.channel === "messenger" || c.channel === "instagram") && (
                      <span className="shrink-0 border border-border px-1 text-[9px] font-medium text-muted-foreground" title={c.channel === "instagram" ? "Instagram Direct" : "Facebook Messenger"}>
                        {c.channel === "instagram" ? "IG" : "FB"}
                      </span>
                    )}
                    <span className={cn("block truncate text-[13px]", unread > 0 ? "font-semibold" : "font-medium")}>
                      {c.name || c.phone || c.email}
                    </span>
                    {c.priority === "urgent" && (
                      <span className="shrink-0 bg-danger/10 px-1 py-0.5 text-[9px] font-medium text-danger">URGENT</span>
                    )}
                    {c.priority === "high" && (
                      <span className="shrink-0 bg-warning/10 px-1 py-0.5 text-[9px] font-medium text-warning">HIGH</span>
                    )}
                    {(c.doNotContact || c.optedOut) && (
                      <span className="shrink-0 bg-warning-muted px-1 py-0.5 text-[9px] text-warning">{c.optedOut ? "STOP" : "DNC"}</span>
                    )}
                  </span>
                  {c.lastMessageBody && (
                    <span className={cn(
                      "mt-0.5 block truncate text-[11px]",
                      unread > 0 ? "font-medium text-foreground" : "text-muted-foreground",
                    )}>
                      {c.lastMessageBody}
                    </span>
                  )}
                  {!c.lastMessageBody && c.company && (
                    <span className="mt-0.5 block truncate text-[11px] text-muted-foreground">{c.company}</span>
                  )}
                  <span className="mt-0.5 flex items-center gap-1.5 text-[10px] text-muted-foreground">
                    <span>{formatDateTime(c.lastMessageAt)}</span>
                    {manyNumbers && c.numberLabel && (
                      <>
                        <span aria-hidden="true">·</span>
                        <span className="truncate">{c.numberLabel}</span>
                      </>
                    )}
                    <span aria-hidden="true">·</span>
                    {c.assignedUserName ? (
                      <span className="truncate">{c.assignedUserName}</span>
                    ) : (
                      <span className="font-medium text-warning">Unassigned</span>
                    )}
                    {c.awaitingSince && c.status !== "snoozed" && (
                      <>
                        <span aria-hidden="true">·</span>
                        <Waiting since={c.awaitingSince} due={c.slaDueAt} />
                      </>
                    )}
                    {c.status === "snoozed" && c.snoozedUntil && (
                      <>
                        <span aria-hidden="true">·</span>
                        <span className="inline-flex items-center gap-0.5"><AlarmClock className="size-2.5" />{formatDateTime(c.snoozedUntil)}</span>
                      </>
                    )}
                  </span>
                </span>
                {unread > 0 && (
                  <span className="mt-1 flex size-5 shrink-0 items-center justify-center bg-accent text-[10px] font-bold text-white">
                    {unread > 99 ? "99+" : unread}
                  </span>
                )}
              </button>
            );
          })}
        </div>
        <div className="flex gap-2 border-t border-border p-2">
          <Button size="sm" variant="ghost" onClick={() => { setBefore("0"); reload(); }}>
            Newest
          </Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={list.data?.length !== 50}
            onClick={() => setBefore(list.data!.at(-1)!.id)}
          >
            Older
          </Button>
        </div>
      </aside>

      {/* ── Panel B + C ── */}
      <div className={cn("min-w-0 flex-1 flex-col", selected ? "flex" : "hidden md:flex")}>
        {selected ? (
          <div className="flex min-h-0 flex-1">
            <div className="flex min-w-0 flex-1 flex-col">
              <ConversationView
                key={selected}
                id={selected}
                tick={ticks[selected] ?? 0}
                onChanged={reload}
                showInfo={showInfo}
                onToggleInfo={toggleInfo}
              />
            </div>
          </div>
        ) : (
          <div className="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center">
            <MessageCircle className="size-8 text-muted-foreground/40" />
            <h2 className="text-sm font-medium">Select a conversation</h2>
            <p className="max-w-xs text-xs text-muted-foreground">
              Customer messages, notes and assignments appear here as they happen.
            </p>
          </div>
        )}
      </div>
    </div>
  );
}

const EMPTY_VIEW: Record<ChatView, string> = {
  overdue: "No customer is past their reply target.",
  mine: "No open chats are assigned to you.",
  unassigned: "Nothing is waiting in Unassigned.",
  collaborating: "You are not following any open chat.",
  mentions: "Nobody has mentioned you in a note.",
  snoozed: "No snoozed chats.",
  closed: "No closed chats.",
  all: "No open chats.",
};

/** Asks the company's AI for a reply the agent then edits; it never sends anything itself. */
function SuggestButton({ chatId, onText }: { chatId: string; onText: (text: string, sources: KnowledgeCitation[]) => void }) {
  const [busy, setBusy] = useState(false);
  return (
    <button
      type="button"
      disabled={busy}
      title="Draft a reply with AI from this conversation, your knowledge and product prices; you edit it before sending"
      className="flex items-center gap-1 text-[11px] font-medium text-muted-foreground hover:text-foreground disabled:opacity-60"
      onClick={async () => {
        setBusy(true);
        try {
          const result = await api<ChatSuggestion>(`/knowledge/chats/${chatId}/suggest`, { method: "POST" });
          onText(result.text, result.sources);
        } catch (e) {
          toast.error(message(e));
        } finally {
          setBusy(false);
        }
      }}
    >
      <Sparkles className="size-3" /> {busy ? "Thinking…" : "Suggest"}
    </button>
  );
}

/** "waiting 12 min", red once past the reply target. */
function Waiting({ since, due }: { since: string; due: string | null }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, []);
  const minutes = Math.max(0, Math.floor((now - new Date(since).getTime()) / 60000));
  const late = !!due && new Date(due).getTime() <= now;
  const text = minutes < 60 ? `${minutes} min` : minutes < 1440 ? `${Math.floor(minutes / 60)} h` : `${Math.floor(minutes / 1440)} d`;
  return (
    <span className={cn("font-medium", late ? "text-danger" : "text-warning")} title={due ? `Reply target ${formatDateTime(due)}` : undefined}>
      waiting {text}
    </span>
  );
}

const AGENT_STATES: { value: AgentState; label: string; dot: string }[] = [
  { value: "available", label: "Available", dot: "bg-success" },
  { value: "busy", label: "Busy", dot: "bg-warning" },
  { value: "away", label: "Away", dot: "bg-muted-foreground" },
];

/** Whether new chats are routed to me. Busy and Away keep current chats but take no new ones. */
function AgentStatusToggle() {
  const state = useApi<AgentStatus>("/whatsapp/agent-status");
  const current = AGENT_STATES.find((s) => s.value === state.data?.status) ?? AGENT_STATES[0];
  async function change(status: AgentState) {
    try {
      await api("/whatsapp/agent-status", {
        method: "PUT",
        body: JSON.stringify({ status, maxOpen: state.data?.maxOpen ?? 0 }),
      });
      state.reload();
      toast.success(status === "available" ? "You will get new chats." : "New chats will go to others.");
    } catch (e) {
      toast.error(message(e));
    }
  }
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="sm" className="h-7 gap-1.5 px-2 text-[11px]" aria-label={`Chat status: ${current.label}`}>
          <span className={cn("size-2", current.dot)} aria-hidden />
          {current.label}
          <ChevronDown className="size-3 text-muted-foreground" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-56">
        <DropdownMenuLabel className="text-[11px] font-normal text-muted-foreground">
          {state.data ? `${state.data.openChats} open chat${state.data.openChats === 1 ? "" : "s"} with you` : "New chats"}
        </DropdownMenuLabel>
        {AGENT_STATES.map((s) => (
          <DropdownMenuItem key={s.value} onSelect={() => void change(s.value)}>
            <span className={cn("size-2", s.dot)} aria-hidden />
            <span className="flex-1">{s.label}</span>
            {s.value === current.value && <Check className="size-3.5" />}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function ConversationView({
  id,
  tick,
  onChanged,
  showInfo,
  onToggleInfo,
}: {
  id: string;
  /** Goes up when the live feed reports a change to this chat. */
  tick: number;
  onChanged: () => void;
  showInfo: boolean;
  onToggleInfo: () => void;
}) {
  const liveThread = useApi<WhatsAppConversation>(
    `/whatsapp/conversations/${encodeURIComponent(id)}`,
  );
  const [before, setBefore] = useState("0");
  const liveMessages = useApi<WhatsAppMessage[]>(
    `/whatsapp/conversations/${encodeURIComponent(id)}/messages?limit=50&before_id=${before}`,
  );
  const [channel, setChannel] = useState<"all" | "whatsapp" | "email" | "call">("whatsapp");
  const thread = liveThread.data;
  const messageRows = liveMessages.data;
  const calls = useApi<CustomerCall[]>(
    !thread?.contactId ? null : `/contacts/${encodeURIComponent(thread.contactId)}/calls`,
  );
  const callRows: TimelineItem[] = (calls.data ?? []).map((call) => ({
    id: `call-${call.id}`,
    channel: "call" as const,
    direction: call.direction === "inbound" ? "inbound" as const : "outbound" as const,
    title: `${callSummary(call)} · ${call.agentName}`,
    body: call.notes || "No notes.",
    createdAt: call.createdAt,
  }));
  const timeline = [...(messageRows?.map((m) => ({
    id: m.id,
    channel: "whatsapp" as const,
    direction: m.direction === "inbound" ? "inbound" as const : m.direction === "outbound" ? "outbound" as const : "internal" as const,
    title: m.direction === "note" ? `Note by ${m.senderName ?? "teammate"}` : m.direction === "system" ? "Update" : m.kind === "template" ? "WhatsApp template" : "WhatsApp message",
    body: m.body,
    status: m.status === "internal" ? undefined : m.status === "accepted" ? "Accepted by Meta · Template" : sentenceCase(m.status),
    createdAt: m.createdAt,
  })) ?? []), ...callRows].sort((a, b) => Date.parse(a.createdAt) - Date.parse(b.createdAt));

  const reloadThread = liveThread.reload;
  const reloadMessages = liveMessages.reload;
  const agents = useApi<ChatAgent[]>("/whatsapp/agents");
  const session = useSession();
  const canWrite = can(session, "leads:write");
  const [replyTo, setReplyTo] = useState<WhatsAppMessage | null>(null);
  const names = useMemo(
    () => Object.fromEntries((agents.data ?? []).map((a) => [a.userId, a.name])),
    [agents.data],
  );
  useEffect(() => {
    if (tick === 0) return;
    reloadThread();
    if (before === "0") reloadMessages();
  }, [tick, reloadThread, reloadMessages, before]);

  const bottom = useRef<HTMLDivElement>(null);
  const lastId = messageRows?.at(-1)?.id;
  useEffect(() => {
    if (before === "0") bottom.current?.scrollIntoView({ block: "end" });
  }, [lastId, before]);

  const handleChanged = useCallback(() => {
    reloadThread();
    onChanged();
  }, [reloadThread, onChanged]);

  return (
    <div className="flex min-h-0 flex-1">
      {/* ── Message area ── */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Header */}
        <div className="flex items-center gap-3 border-b border-border bg-surface px-4 py-2.5">
          <Button size="icon" variant="ghost" asChild className="md:hidden">
            <Link href="/inbox" aria-label="Back to conversations">
              <ChevronLeft className="size-4" />
            </Link>
          </Button>
          <div className="min-w-0 flex-1">
            {thread ? (
              <div className="flex min-w-0 items-center gap-2.5">
                <div className="relative">
                  <CustomerAvatar name={thread.name || thread.phone || "Customer"} color="#4169e1" />
                  <span className={cn(
                    "absolute -bottom-0.5 -right-0.5 size-2.5 border-2 border-surface",
                    statusColors[thread.status ?? "open"] ?? "bg-muted-foreground",
                  )} />
                </div>
                <div className="min-w-0 sm:min-w-[9rem]">
                  <div className="flex items-center gap-2">
                    <Link
                      href={`/customers/${thread.contactId}`}
                      className="truncate text-sm font-semibold hover:text-accent"
                    >
                      {thread.name || thread.phone}
                    </Link>
                    <span className={cn(
                      "hidden shrink-0 px-1.5 py-0.5 text-[10px] font-medium sm:inline",
                      thread.status === "open" ? "bg-success-muted text-success"
                        : thread.status === "pending" ? "bg-warning-muted text-warning"
                          : "bg-surface-2 text-muted-foreground",
                    )} title={statusLabel(thread)}>
                      {thread.status === "snoozed" ? "Snoozed" : statusLabel(thread)}
                    </span>
                  </div>
                  <p className="mt-0.5 truncate text-[11px] text-muted-foreground">
                    {thread.phone ?? (thread.numberNotShared ? `${thread.username ? `@${thread.username} · ` : ""}Number not shared` : null)}
                    {thread.company && <> · {thread.company}</>}
                    {" · "}
                    {thread.assignedUserName ? <>With <span className="text-foreground">{thread.assignedUserName}</span></> : <span className="font-medium text-warning">Unassigned</span>}
                    {thread.members.length > 0 && <> · {thread.members.length} following</>}
                  </p>
                </div>
              </div>
            ) : (
              <p role="status" className="text-sm">
                {liveThread.error || <span className="inline-flex items-center gap-2"><Loader2 className="size-4 animate-spin" /> Loading…</span>}
              </p>
            )}
          </div>
          <div className="flex items-center gap-1">
            {thread && liveThread.data ? (
              <CustomerCallButton
                contactId={liveThread.data.contactId}
                name={liveThread.data.name || liveThread.data.phone || "this customer"}
                phone={liveThread.data.phone}
                doNotContact={liveThread.data.doNotContact}
                conversation={liveThread.data}
                onChanged={calls.reload}
              />
            ) : null}
            {thread && <ChatActions thread={thread} onChanged={() => { reloadMessages(); handleChanged(); }} />}
            <Button
              size="icon"
              variant={showInfo ? "secondary" : "ghost"}
              onClick={onToggleInfo}
              className="hidden lg:flex"
              aria-label="Toggle customer info"
            >
              <Info className="size-3.5" />
            </Button>
          </div>
        </div>

        {/* Channel tabs */}
        <div className="border-b border-border bg-surface px-4 pt-1">
          <div className="flex items-center gap-1" role="tablist" aria-label="Conversation channels">
            {(thread?.channel === "email"
              ? ([
                  ["whatsapp", Mail, "Email"],
                  ["all", List, "All activity"],
                  ["call", Phone, "Calls"],
                ] as const)
              : ([
                  ["whatsapp", MessageCircle, "WhatsApp"],
                  ["all", List, "All activity"],
                  ["email", Mail, "Email"],
                  ["call", Phone, "Calls"],
                ] as const)
            ).map(([key, Icon, label]) => (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={channel === key}
                onClick={() => setChannel(key)}
                className={cn(
                  "inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors",
                  channel === key
                    ? "border-accent text-foreground"
                    : "border-transparent text-muted-foreground hover:border-border hover:text-foreground",
                )}
              >
                <Icon className="size-3.5" />
                {label}
              </button>
            ))}
          </div>
        </div>

        {/* Messages */}
        {channel === "whatsapp" ? (
          <WhatsAppMessages
            names={names}
            conversationId={id}
            canWrite={canWrite}
            onReply={(m) => {
              setReplyTo(m);
              window.dispatchEvent(new CustomEvent("janus:chat-compose", { detail: "reply" }));
            }}
            onChanged={reloadMessages}
            messages={messageRows}
            loading={liveMessages.loading}
            error={liveMessages.error}
            before={before}
            onLoadOlder={() => messageRows && messageRows.length === 50 && setBefore(messageRows[0].id)}
            hasOlder={messageRows?.length === 50}
            bottomRef={bottom}
          />
        ) : channel === "all" ? (
          <UnifiedTimeline timeline={timeline} loading={liveMessages.loading} />
        ) : channel === "call" ? (
          <UnifiedTimeline timeline={callRows} loading={calls.loading && !calls.data} />
        ) : thread ? (
          <OtherChannel thread={thread} />
        ) : null}

        {/* Composer */}
        {thread && (channel === "all" || channel === "whatsapp") && (
          <Composer
            thread={thread}
            agents={agents.data ?? []}
            replyTo={replyTo}
            onClearReply={() => setReplyTo(null)}
            onSent={() => {
              setBefore("0");
              reloadMessages();
              reloadThread();
              onChanged();
            }}
          />
        )}
      </div>

      {/* ── Panel C: Customer info ── */}
      {showInfo && thread && (
        <aside className="hidden h-full w-[280px] shrink-0 border-l border-border bg-surface lg:block 2xl:w-[300px]">
          <InfoPanel thread={thread} onChanged={handleChanged} onCollapse={onToggleInfo} />
        </aside>
      )}
      {!showInfo && thread && (
        <aside className="hidden h-full w-10 shrink-0 flex-col items-center gap-2 border-l border-border bg-surface py-3 lg:flex">
          <button
            type="button"
            onClick={onToggleInfo}
            aria-label="Show customer details"
            title="Show customer details"
            className="flex size-8 items-center justify-center text-muted-foreground hover:bg-surface-2 hover:text-foreground"
          >
            <PanelRightOpen className="size-4" />
          </button>
          <span className="flex size-7 items-center justify-center bg-accent-muted text-[11px] font-semibold text-accent" title={thread.name || thread.phone || ""}>
            {(thread.name || thread.phone || "?").trim().charAt(0).toUpperCase()}
          </span>
        </aside>
      )}
    </div>
  );
}

function WhatsAppMessages({
  names,
  conversationId,
  canWrite,
  onReply,
  onChanged,
  messages,
  loading,
  error,
  before,
  onLoadOlder,
  hasOlder,
  bottomRef,
}: {
  names: Record<string, string>;
  conversationId: string;
  canWrite: boolean;
  onReply: (m: WhatsAppMessage) => void;
  onChanged: () => void;
  messages: WhatsAppMessage[] | undefined;
  loading: boolean;
  error: string | null | undefined;
  before: string;
  onLoadOlder: () => void;
  hasOlder: boolean;
  bottomRef: React.RefObject<HTMLDivElement | null>;
}) {
  let lastDate = "";
  return (
    <div className="flex-1 overflow-y-auto bg-surface-2/30 px-4 py-3">
      {error && <p role="alert" className="mb-3 text-sm text-danger">{error}</p>}
      {loading && !messages && <p role="status" className="text-sm">Loading messages…</p>}
      <div className="mx-auto flex max-w-2xl flex-col gap-1">
        {hasOlder && (
          <Button size="sm" variant="ghost" className="mb-2 self-center" onClick={onLoadOlder}>
            Load older messages
          </Button>
        )}
        {before !== "0" && (
          <p className="mb-2 text-center text-xs text-muted-foreground">
            Viewing older messages.
          </p>
        )}
        {messages?.length === 0 && (
          <p className="py-8 text-center text-sm text-muted-foreground">
            No messages yet. Send an approved template to start the conversation.
          </p>
        )}
        {messages?.filter((m) => m.kind !== "reaction" || m.status === "failed").map((m) => {
          const msgDate = formatDate(m.createdAt);
          const showDate = msgDate !== lastDate;
          lastDate = msgDate;
          return (
            <div key={m.id}>
              {showDate && (
                <div className="my-3 flex items-center justify-center">
                  <span className="bg-surface-2 px-3 py-1 text-[10px] font-medium text-muted-foreground shadow-sm">
                    {msgDate}
                  </span>
                </div>
              )}
              {isInternal(m) ? <ChatLine m={m} names={names} /> : (
                <MessageBubble m={m} conversationId={conversationId} canWrite={canWrite} onReply={onReply} onChanged={onChanged} />
              )}
            </div>
          );
        })}
        <div ref={bottomRef} />
      </div>
    </div>
  );
}

function UnifiedTimeline({
  timeline,
  loading,
}: {
  timeline: TimelineItem[];
  loading: boolean;
}) {
  return (
    <div className="flex-1 overflow-y-auto bg-surface-2/30 p-4">
      {loading && <p role="status" className="mx-auto max-w-2xl text-sm">Loading activity…</p>}
      {!loading && timeline.length === 0 && (
        <p className="mx-auto max-w-2xl border border-dashed border-border p-8 text-center text-sm text-muted-foreground">
          No activity yet. Messages, email updates, and call notes will appear here as one timeline.
        </p>
      )}
      <div className="mx-auto flex max-w-2xl flex-col gap-3">
        {timeline.map((item) => {
          const Icon = item.channel === "whatsapp" ? MessageCircle : item.channel === "email" ? Mail : Phone;
          const channelLabel = item.channel === "whatsapp" ? "WhatsApp" : item.channel === "email" ? "Email" : "Call";
          const outgoing = item.direction === "outbound";
          const internal = item.direction === "internal";
          return (
            <article key={item.id} className={cn("flex max-w-[88%]", outgoing ? "self-end" : internal ? "self-center" : "self-start")}>
              <div className={cn("min-w-0 border p-3 shadow-sm", outgoing ? "border-accent-border bg-accent-muted" : internal ? "border-border bg-surface-2" : "border-border bg-surface")}>
                <div className="flex flex-wrap items-center gap-2">
                  <div className="flex items-center gap-1.5 text-[11px] font-medium"><Icon className="size-3.5 text-muted-foreground" />{channelLabel}</div>
                  <span className="text-[10.5px] text-muted-foreground">{item.title}</span>
                  <time className="text-[10.5px] text-muted-foreground">{formatDateTime(item.createdAt)}</time>
                </div>
                <p className="mt-2 whitespace-pre-wrap text-[13px] leading-relaxed text-foreground/90">{item.body}</p>
                {item.status && <p className="mt-2 text-[10.5px] text-muted-foreground">{item.status}</p>}
              </div>
            </article>
          );
        })}
      </div>
    </div>
  );
}

/** From a WhatsApp chat: the same customer's email chat on one of the company's inboxes. */
function OtherChannel({ thread }: { thread: WhatsAppConversation }) {
  const session = useSession();
  const router = useRouter();
  const mailboxes = (useApi<WhatsAppConnection[]>("/whatsapp/numbers").data ?? []).filter(
    (n) => n.channel === "email" && n.status === "connected",
  );
  const [busy, setBusy] = useState(false);
  async function open(numberId: string) {
    setBusy(true);
    try {
      const chat = await api<WhatsAppConversation>("/whatsapp/conversations", {
        method: "POST",
        body: JSON.stringify({ contactId: Number(thread.contactId), numberId: Number(numberId) }),
      });
      router.replace(`/inbox?c=${chat.id}`, { scroll: false });
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="flex-1 overflow-y-auto p-4">
      <div className="mx-auto flex max-w-xl flex-col gap-3 border border-border bg-surface p-4 text-sm">
        <div className="flex items-center gap-2">
          <Mail className="size-4 text-info" />
          <h3 className="font-semibold">Email {thread.name || "this customer"}</h3>
        </div>
        {!thread.email ? (
          <p className="text-xs text-muted-foreground">
            No email address on file. <Link href={`/customers/${thread.contactId}`} className="text-accent">Add one to the customer</Link>.
          </p>
        ) : mailboxes.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            {mayOpenPlugins(session.permissions)
              ? <>Connect an email inbox in Business Management → Plugins (<Link href="/plugins?workspace=business&plugin=email_inbox" className="text-accent">Open Plugins in Business Management</Link>) to
                email customers from Chats, with replies coming back here.</>
              : "Ask an owner or admin to connect the company's email inbox to email customers from Chats."}
          </p>
        ) : (
          <>
            <p className="text-xs text-muted-foreground">
              Opens the email chat with {thread.email}. Notes, owner and lead stay with the customer.
            </p>
            <div className="flex flex-wrap gap-2">
              {mailboxes.map((m) => (
                <Button key={m.id} size="sm" variant="outline" disabled={busy} onClick={() => void open(m.id)}>
                  <Mail className="size-3.5" /> From {m.displayPhone}
                </Button>
              ))}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function Composer({
  thread,
  agents,
  replyTo,
  onClearReply,
  onSent,
}: {
  thread: WhatsAppConversation;
  agents: ChatAgent[];
  replyTo: WhatsAppMessage | null;
  onClearReply: () => void;
  onSent: () => void;
}) {
  const [tab, setTab] = useState<"reply" | "note">("reply");
  useEffect(() => {
    function onCompose(e: Event) {
      const want = (e as CustomEvent<string>).detail === "note" ? "note" : "reply";
      setTab(want);
      requestAnimationFrame(() => {
        document.querySelector<HTMLTextAreaElement>(want === "note" ? "[data-chat-note]" : "[data-chat-reply]")?.focus();
      });
    }
    window.addEventListener("janus:chat-compose", onCompose);
    return () => window.removeEventListener("janus:chat-compose", onCompose);
  }, []);
  return (
    <div className="shrink-0 border-t border-border bg-surface">
      <div className="mx-auto flex max-w-2xl items-center gap-1 px-3 pt-2" role="tablist" aria-label="Write">
        {([["reply", MessageCircle, "Reply"], ["note", StickyNote, "Note"]] as const).map(([key, Icon, label]) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={tab === key}
            onClick={() => setTab(key)}
            className={cn(
              "inline-flex items-center gap-1.5 border-b-2 px-2.5 py-1 text-xs font-medium",
              tab === key
                ? key === "note" ? "border-warning text-warning" : "border-accent text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            <Icon className="size-3.5" />
            {label}
          </button>
        ))}
        {tab === "note" && <span className="ml-2 text-[11px] text-muted-foreground">Only your team sees notes. Type @ to mention someone.</span>}
      </div>
      {tab === "note" ? (
        <NoteComposer thread={thread} agents={agents} onSent={onSent} />
      ) : (
        thread.channel === "email" ? (
          <EmailComposer thread={thread} replyTo={replyTo} onClearReply={onClearReply} onSent={onSent} />
        ) : (
          <ReplyComposer thread={thread} replyTo={replyTo} onClearReply={onClearReply} onSent={onSent} />
        )
      )}
    </div>
  );
}

function NoteComposer({
  thread,
  agents,
  onSent,
}: {
  thread: WhatsAppConversation;
  agents: ChatAgent[];
  onSent: () => void;
}) {
  const session = useSession();
  const me = String(session.user.id);
  const [body, setBody] = useState("");
  const [caret, setCaret] = useState(0);
  const [busy, setBusy] = useState(false);
  const [pick, setPick] = useState(0);
  const box = useRef<HTMLTextAreaElement>(null);
  // The word being typed after "@", if any.
  const typing = /(^|\s)@([^\s@]*)$/.exec(body.slice(0, caret));
  const options = typing
    ? agents.filter((a) => a.userId !== me && a.name.toLowerCase().includes(typing[2].toLowerCase())).slice(0, 6)
    : [];
  function choose(agent: ChatAgent) {
    if (!typing) return;
    const start = caret - typing[2].length - 1;
    const next = `${body.slice(0, start)}@${agent.name} ${body.slice(caret)}`;
    setBody(next);
    const at = start + agent.name.length + 2;
    setCaret(at);
    setPick(0);
    requestAnimationFrame(() => { box.current?.focus(); box.current?.setSelectionRange(at, at); });
  }
  async function save() {
    if (!body.trim() || busy) return;
    const mentions = agents.filter((a) => a.userId !== me && body.includes(`@${a.name}`)).map((a) => a.userId);
    setBusy(true);
    try {
      await api(`/whatsapp/conversations/${thread.id}/notes`, {
        method: "POST",
        body: JSON.stringify({ body: body.trim(), mentions }),
      });
      setBody("");
      onSent();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <form
      className="p-3"
      onSubmit={(e) => { e.preventDefault(); void save(); }}
    >
      <div className="relative mx-auto flex max-w-2xl flex-col gap-2">
        {options.length > 0 && (
          <ul role="listbox" aria-label="Mention a teammate" className="absolute bottom-full left-0 z-10 mb-1 w-64 border border-border bg-surface shadow-md">
            {options.map((a, i) => (
              <li key={a.userId}>
                <button
                  type="button"
                  role="option"
                  aria-selected={i === pick}
                  onMouseDown={(e) => { e.preventDefault(); choose(a); }}
                  className={cn("flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs", i === pick ? "bg-accent-muted" : "hover:bg-surface-2")}
                >
                  <span className={cn("size-1.5", a.status === "available" ? "bg-success" : a.status === "busy" ? "bg-warning" : "bg-muted-foreground")} aria-hidden />
                  <span className="flex-1 truncate">{a.name}</span>
                  <span className="text-[10px] text-muted-foreground">{a.openChats} open</span>
                </button>
              </li>
            ))}
          </ul>
        )}
        <Textarea
          ref={box}
          data-chat-note
          aria-label="Internal note"
          placeholder="Write a note for your team… (Enter to save)"
          value={body}
          maxLength={4000}
          disabled={busy}
          className="min-h-16 border-warning/40 bg-warning-muted text-[13px]"
          onChange={(e) => { setBody(e.target.value); setCaret(e.target.selectionStart); setPick(0); }}
          onSelect={(e) => setCaret((e.target as HTMLTextAreaElement).selectionStart)}
          onKeyDown={(e) => {
            if (options.length) {
              if (e.key === "ArrowDown") { e.preventDefault(); setPick((p) => (p + 1) % options.length); return; }
              if (e.key === "ArrowUp") { e.preventDefault(); setPick((p) => (p - 1 + options.length) % options.length); return; }
              if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); choose(options[pick]); return; }
            }
            if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void save(); }
          }}
        />
        <div className="flex justify-end">
          <Button type="submit" size="sm" variant="outline" disabled={busy || !body.trim()} className="border-warning/50">
            {busy ? <Loader2 className="size-3.5 animate-spin" /> : <StickyNote className="size-3.5" />}
            Save note
          </Button>
        </div>
      </div>
    </form>
  );
}

/** An email reply: subject (Re: their subject when left empty), message and one attachment.
 * Enter adds a line; Ctrl or Cmd + Enter sends. */
function EmailComposer({
  thread,
  replyTo,
  onClearReply,
  onSent,
}: {
  thread: WhatsAppConversation;
  replyTo: WhatsAppMessage | null;
  onClearReply: () => void;
  onSent: () => void;
}) {
  const session = useSession();
  const allowed = can(session, "leads:write") && !!session.user.email_verified_at;
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [basis, setBasis] = useState<KnowledgeCitation[] | null>(null);
  const [file, setFile] = useState<ChatMediaFile | null>(null);
  const [busy, setBusy] = useState(false);
  const [uploading, setUploading] = useState(false);
  const attempt = useRef<{ signature: string; key: string } | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const fallback = thread.subject ? (thread.subject.toLowerCase().startsWith("re:") ? thread.subject : `Re: ${thread.subject}`) : "Subject";
  if (!allowed)
    return <p className="p-4 text-sm text-muted-foreground">Verify your email and ask for lead write access to send emails.</p>;
  if (thread.doNotContact)
    return <p className="bg-warning/5 p-4 text-sm text-warning">Outbound communication is suppressed for this customer.</p>;
  async function attach(picked: File | undefined) {
    if (!picked) return;
    setUploading(true);
    try {
      const form = new FormData();
      form.append("file", picked);
      setFile(await api<ChatMediaFile>(`/whatsapp/conversations/${thread.id}/media`, { method: "POST", body: form }));
    } catch (e) {
      toast.error(message(e));
    } finally {
      setUploading(false);
      if (input.current) input.current.value = "";
    }
  }
  async function send() {
    if (busy || uploading || (!body.trim() && !file)) return;
    const payload = {
      kind: "email",
      subject: subject.trim(),
      body,
      ...(file ? { mediaId: Number(file.id) } : {}),
      ...(replyTo ? { replyToId: Number(replyTo.id) } : {}),
    };
    const signature = JSON.stringify(payload);
    if (attempt.current?.signature !== signature) attempt.current = { signature, key: crypto.randomUUID() };
    setBusy(true);
    try {
      await api(`/whatsapp/conversations/${thread.id}/messages`, {
        method: "POST",
        body: signature,
        headers: { "Idempotency-Key": attempt.current.key },
      });
      setBody("");
      setSubject("");
      setFile(null);
      onClearReply();
      attempt.current = null;
      onSent();
      toast.success("Email queued.");
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <form className="max-h-[45vh] overflow-y-auto p-3" onSubmit={(e) => { e.preventDefault(); void send(); }}>
      <div className="mx-auto flex max-w-2xl flex-col gap-2">
        <p className="text-[11px] text-muted-foreground">
          To <span className="text-foreground">{thread.email}</span> from {thread.numberLabel}
        </p>
        {replyTo && (
          <div className="flex items-start gap-2 border-l-2 border-accent bg-surface-2 px-2 py-1 text-[11px]">
            <span className="min-w-0 flex-1 truncate">Replying to: {replyTo.subject || replyTo.body}</span>
            <button type="button" aria-label="Cancel reply" onClick={onClearReply}><X className="size-3" /></button>
          </div>
        )}
        <Input aria-label="Subject" value={subject} maxLength={500} placeholder={fallback} onChange={(e) => setSubject(e.target.value)} className="h-8 text-[13px]" />
        <Textarea
          data-chat-reply
          aria-label="Email message"
          placeholder="Write your email… (Ctrl/Cmd + Enter to send)"
          value={body}
          maxLength={4096}
          className="min-h-28 text-[13px]"
          onChange={(e) => setBody(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void send(); }
          }}
          onDrop={(e) => {
            const dropped = e.dataTransfer.files?.[0];
            if (dropped) { e.preventDefault(); void attach(dropped); }
          }}
        />
        <div className="flex items-center gap-2">
          <input ref={input} type="file" className="hidden" onChange={(e) => void attach(e.target.files?.[0])} />
          <button type="button" onClick={() => input.current?.click()} disabled={uploading} className="flex items-center gap-1 text-[11px] font-medium text-muted-foreground hover:text-foreground">
            <Paperclip className="size-3" /> {uploading ? "Uploading…" : "Attach"}
          </button>
          <SuggestButton chatId={thread.id} onText={(text, sources) => { setBody(text); setBasis(sources); }} />
          {file && (
            <span className="flex min-w-0 items-center gap-1 bg-surface-2 px-2 py-0.5 text-[11px]">
              <span className="truncate">{file.filename}</span>
              <button type="button" aria-label="Remove attachment" onClick={() => setFile(null)}><X className="size-3" /></button>
            </span>
          )}
          <Button className="ml-auto" size="sm" disabled={busy || uploading || (!body.trim() && !file)}>
            <Send className="size-3.5" /> {busy ? "Sending…" : "Send email"}
          </Button>
        </div>
        {basis && body.trim() && <SuggestionBasis sources={basis} />}
      </div>
    </form>
  );
}

function ReplyComposer({
  thread,
  replyTo,
  onClearReply,
  onSent,
}: {
  thread: WhatsAppConversation;
  replyTo: WhatsAppMessage | null;
  onClearReply: () => void;
  onSent: () => void;
}) {
  const session = useSession();
  const allowed = can(session, "leads:write") && !!session.user.email_verified_at;
  const [clock, setClock] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setClock(Date.now()), 5000);
    return () => clearInterval(timer);
  }, []);
  // Messenger / Instagram: Meta allows replies for 24 hours after the customer's last message
  // (7 days for a person, with Meta's Human Agent approval); there are no templates.
  const metaChat = thread.channel === "messenger" || thread.channel === "instagram";
  const standardOpen = !!thread.replyWindowEndsAt && new Date(thread.replyWindowEndsAt).getTime() > clock;
  const humanAgent = metaChat && !standardOpen && !!thread.extendedWindowEndsAt && new Date(thread.extendedWindowEndsAt).getTime() > clock;
  const windowOpen = standardOpen || humanAgent;
  const [mode, setMode] = useState<"text" | "template">(windowOpen ? "text" : "template");
  const [body, setBody] = useState("");
  const [basis, setBasis] = useState<KnowledgeCitation[] | null>(null);
  const [selected, setSelected] = useState("");
  const [parameters, setParameters] = useState<string[]>([]);
  const [optIn, setOptIn] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [showQuickReplies, setShowQuickReplies] = useState(false);
  const [managing, setManaging] = useState(false);
  const [pick, setPick] = useState(0);
  const [file, setFile] = useState<ChatMediaFile | null>(null);
  const [uploading, setUploading] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const lastTyping = useRef(0);
  async function attach(picked: File | undefined) {
    if (!picked) return;
    setUploading(true);
    setError("");
    try {
      const form = new FormData();
      form.append("file", picked);
      setFile(await api<ChatMediaFile>(`/whatsapp/conversations/${thread.id}/media`, { method: "POST", body: form }));
    } catch (e) {
      toast.error(message(e));
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  }
  // "typing…" on the customer's phone, at most every 20 seconds while writing.
  function typing() {
    if (Date.now() - lastTyping.current < 20_000) return;
    lastTyping.current = Date.now();
    void api(`/whatsapp/conversations/${thread.id}/typing`, { method: "POST" }).catch(() => undefined);
  }
  const attempt = useRef<{ signature: string; key: string } | null>(null);
  const numberQuery = thread.numberId ? `?number_id=${thread.numberId}` : "";
  const chatNumber = useApi<WhatsAppConnection[]>("/whatsapp/numbers").data?.find((n) => n.id === thread.numberId);
  // Free text needs the window open and a provider that allows it (templates still work).
  const canReply = windowOpen && (!chatNumber || chatNumber.capabilities.includes("session"));
  const templates = useApi<WhatsAppTemplate[]>(
    allowed && mode === "template" ? `/whatsapp/templates${numberQuery}` : null,
  );
  const quickReplies = useApi<QuickReply[]>(allowed ? "/whatsapp/quick-replies" : null);
  const values = useApi<Record<string, string>>(allowed ? `/whatsapp/conversations/${thread.id}/variables` : null).data;
  const usage = useApi<ChatUsage>(allowed ? `/whatsapp/usage${numberQuery}` : null);
  const reloadUsage = usage.reload;
  // "/price" at the start of the box finds a quick reply by its title.
  const slash = mode === "text" ? /^\/(\S*)$/.exec(body) : null;
  const slashMatches = slash
    ? (quickReplies.data ?? []).filter((q) => q.title.toLowerCase().includes(slash[1].toLowerCase())).slice(0, 6)
    : [];
  function applyReply(qr: QuickReply) {
    setBody(fillVariables(qr.body, values));
    setShowQuickReplies(false);
    setPick(0);
  }
  const window_ = thread.replyWindowEndsAt ? windowLeft(thread.replyWindowEndsAt, clock) : null;
  const freeLeft = usage.data ? Math.max(0, usage.data.freeServicePerMonth - usage.data.serviceThisMonth) : null;
  const costHint = mode === "template"
    ? "Template: Meta charges per message by category (marketing, utility, authentication)."
    : freeLeft === null
      ? ""
      : freeLeft > 0
        ? `Service reply: free (${formatNumber(freeLeft)} of ${formatNumber(usage.data!.freeServicePerMonth)} free left this month)`
        : "Service reply: this month's free replies are used; Meta charges per message.";
  /** WhatsApp's own button: one tap and the customer's number comes back, saved on the customer. */
  async function askNumber() {
    setBusy(true);
    setError("");
    try {
      await api(`/whatsapp/conversations/${thread.id}/messages`, {
        method: "POST",
        body: JSON.stringify({ kind: "contact_request", body: "Please share your phone number so we can call you and keep your details in one place." }),
        headers: { "Idempotency-Key": crypto.randomUUID() },
      });
      onSent();
      toast.success("Asked the customer for their number.");
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  const template = templates.data?.find((t) => `${t.name}:${t.language}` === selected);
  const preview = template
    ? [
        template.header,
        template.body.replace(
          /\{\{(\d+)\}\}/g,
          (match, n) => parameters[Number(n) - 1] || match,
        ),
        template.footer,
      ]
        .filter(Boolean)
        .join("\n")
    : "";

  if (!allowed)
    return (
      <p className="p-4 text-sm text-muted-foreground">
        Verify your email and ask for lead write access to send messages. You can still write notes.
      </p>
    );
  if (chatNumber && !chatNumber.capabilities.includes("session") && !chatNumber.capabilities.includes("templates"))
    return (
      <p className="p-4 text-sm text-muted-foreground">
        This chat came in on {chatNumber.label || chatNumber.displayPhone}, which is on {chatNumber.providerLabel}.
        Its API does not let Janus send, so reply from {chatNumber.providerLabel}. Notes, owners and the lead work here as usual.
      </p>
    );
  if (metaChat && !windowOpen)
    return (
      <p className="bg-surface-2 p-4 text-sm text-muted-foreground">
        {thread.channel === "instagram" ? "Instagram" : "Messenger"} lets a business reply only within{" "}
        {thread.extendedWindowEndsAt !== null && thread.extendedWindowEndsAt !== undefined ? "7 days" : "24 hours"} of the customer&apos;s last
        message{thread.lastInboundAt ? `, which was ${formatDateTime(thread.lastInboundAt)}` : ""}. There are no templates
        on {thread.channel === "instagram" ? "Instagram" : "Messenger"}: you can reply as soon as they write again. Notes, owners
        and the lead work here as usual.
      </p>
    );
  if (thread.optedOut)
    return (
      <p className="bg-warning/5 p-4 text-sm text-warning">
        This customer sent STOP, so messages are blocked. They can write START to hear from you again.
      </p>
    );
  if (thread.doNotContact)
    return (
      <p className="bg-warning/5 p-4 text-sm text-warning">
        Outbound communication is suppressed for this customer.
      </p>
    );

  return (
    <>
    <form
      className="max-h-[40vh] overflow-y-auto p-3"
      onSubmit={async (e) => {
        e.preventDefault();
        if (busy) return;
        const payload =
          mode === "text" && file
            ? { kind: file.kind === "sticker" ? "image" : file.kind, body: file.kind === "audio" ? "" : body, mediaId: Number(file.id), replyToId: replyTo ? Number(replyTo.id) : undefined }
          : mode === "text"
            ? { kind: mode, body, replyToId: replyTo ? Number(replyTo.id) : undefined }
            : {
                kind: mode,
                templateName: template?.name,
                language: template?.language,
                parameters,
                optInConfirmed: optIn,
              };
        const signature = JSON.stringify(payload);
        if (attempt.current?.signature !== signature)
          attempt.current = { signature, key: crypto.randomUUID() };
        setBusy(true);
        setError("");
        try {
          await api(`/whatsapp/conversations/${thread.id}/messages`, {
            method: "POST",
            body: signature,
            headers: { "Idempotency-Key": attempt.current!.key },
          });
          setBody("");
          setFile(null);
          onClearReply();
          setParameters(template ? Array(template.parameterCount).fill("") : []);
          setOptIn(false);
          attempt.current = null;
          onSent();
          reloadUsage();
          toast.success("Message queued.");
        } catch (e) {
          setError(message(e));
          onSent();
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="mx-auto flex max-w-2xl flex-col gap-2">
        {thread.canAskNumber && (
          <div className="flex flex-wrap items-center gap-2 border border-border bg-surface-2 px-3 py-2 text-xs">
            <span className="min-w-0 flex-1 text-muted-foreground">
              This customer has not shared their phone number. You can still chat here.
            </span>
            <Button type="button" size="sm" variant="outline" disabled={busy || !canReply} onClick={() => void askNumber()}>
              <Phone className="size-3.5" /> Ask for number
            </Button>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <select
            id="message-mode"
            className={cn(selectClass, "w-auto text-xs")}
            value={mode}
            disabled={busy}
            onChange={(e) => setMode(e.target.value as "text" | "template")}
          >
            <option value="text" disabled={!canReply}>Text reply</option>
            {!metaChat && <option value="template">Template</option>}
          </select>
          <span
            className={cn("text-[11px]", window_?.urgent ? "font-medium text-warning" : "text-muted-foreground")}
            title={thread.replyWindowEndsAt ? `Customers can get free-form replies until ${formatDateTime(thread.replyWindowEndsAt)}` : undefined}
          >
            {humanAgent && thread.extendedWindowEndsAt
              ? `Past 24 hours: a person may reply until ${formatDateTime(thread.extendedWindowEndsAt)} (Human Agent)`
              : window_ ? window_.text : "No reply window yet · templates only"}
          </span>
          {mode === "text" && canReply && (!chatNumber || chatNumber.capabilities.includes("media")) && (
            <>
              <input
                ref={fileInput}
                type="file"
                className="hidden"
                accept="image/jpeg,image/png,video/mp4,video/3gpp,audio/*,application/pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.csv,.txt"
                onChange={(e) => void attach(e.target.files?.[0])}
              />
              <button
                type="button"
                onClick={() => fileInput.current?.click()}
                disabled={uploading}
                className="flex items-center gap-1 text-[11px] font-medium text-muted-foreground hover:text-foreground"
                title="Photo, video, audio or document (or paste / drop it in the box)"
              >
                <Paperclip className="size-3" /> Attach
              </button>
            </>
          )}
          {mode === "text" && (
            <button
              type="button"
              onClick={() => setShowQuickReplies((v) => !v)}
              className={cn("ml-auto flex items-center gap-1 text-[11px] font-medium", showQuickReplies ? "text-accent" : "text-muted-foreground hover:text-foreground")}
              title="Or type / in the message box"
            >
              <Zap className="size-3" /> Quick replies
            </button>
          )}
          {mode === "text" && canReply && (
            <SuggestButton chatId={thread.id} onText={(text, sources) => { setBody(text); setBasis(sources); }} />
          )}
        </div>
        {basis && body.trim() && mode === "text" && <SuggestionBasis sources={basis} />}
        {showQuickReplies && mode === "text" && (
          <div className="flex flex-wrap gap-1.5 border border-border bg-surface-2 p-2">
            {quickReplies.loading && <span className="text-xs text-muted-foreground">Loading…</span>}
            {quickReplies.data?.length === 0 && <span className="text-xs text-muted-foreground">No quick replies saved yet.</span>}
            {quickReplies.data?.map((qr) => (
              <button
                key={qr.id}
                type="button"
                onClick={() => applyReply(qr)}
                className="bg-surface px-2 py-1 text-xs hover:bg-accent-muted"
                title={fillVariables(qr.body, values)}
              >
                {qr.title}
              </button>
            ))}
            <button type="button" onClick={() => setManaging(true)} className="ml-auto text-xs text-accent">
              Manage…
            </button>
          </div>
        )}
        {mode === "text" ? (
          <div className="relative">
          {slashMatches.length > 0 && (
            <ul role="listbox" aria-label="Quick replies" className="absolute bottom-full left-0 z-10 mb-1 w-80 border border-border bg-surface shadow-md">
              {slashMatches.map((qr, i) => (
                <li key={qr.id}>
                  <button
                    type="button"
                    role="option"
                    aria-selected={i === pick}
                    onMouseDown={(e) => { e.preventDefault(); applyReply(qr); }}
                    className={cn("flex w-full flex-col px-3 py-1.5 text-left", i === pick ? "bg-accent-muted" : "hover:bg-surface-2")}
                  >
                    <span className="text-xs font-medium">/{qr.title}</span>
                    <span className="truncate text-[11px] text-muted-foreground">{fillVariables(qr.body, values)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {(replyTo || file || uploading) && (
            <div className="mb-1 flex flex-col gap-1">
              {replyTo && (
                <div className="flex items-start gap-2 border-l-2 border-accent bg-surface-2 px-2 py-1 text-[11px]">
                  <span className="min-w-0 flex-1">
                    <span className="block font-medium">Replying to {replyTo.direction === "inbound" ? "the customer" : "your message"}</span>
                    <span className="line-clamp-1 text-muted-foreground">{replyTo.body || replyTo.media?.filename || "Attachment"}</span>
                  </span>
                  <button type="button" aria-label="Cancel reply" onClick={onClearReply} className="text-muted-foreground hover:text-foreground"><X className="size-3" /></button>
                </div>
              )}
              {uploading && <p className="text-[11px] text-muted-foreground">Uploading…</p>}
              {file && (
                <div className="flex items-center gap-2 border border-border bg-surface-2 px-2 py-1 text-[11px]">
                  <Paperclip className="size-3 text-accent" />
                  <span className="min-w-0 flex-1 truncate">{file.filename} · {file.kind}{file.kind === "audio" ? " (no caption)" : ", the text below is its caption"}</span>
                  <button type="button" aria-label="Remove attachment" onClick={() => setFile(null)} className="text-muted-foreground hover:text-foreground"><X className="size-3" /></button>
                </div>
              )}
            </div>
          )}
          <Textarea
            data-chat-reply
            onPaste={(e) => {
              const pasted = e.clipboardData.files?.[0];
              if (pasted) { e.preventDefault(); void attach(pasted); }
            }}
            onDrop={(e) => {
              const dropped = e.dataTransfer.files?.[0];
              if (dropped) { e.preventDefault(); void attach(dropped); }
            }}
            aria-label="Reply to customer"
            placeholder="Type a message, or / for quick replies (Enter to send, Shift+Enter for new line)"
            value={body}
            onChange={(e) => { setBody(e.target.value); setPick(0); if (e.target.value) typing(); }}
            maxLength={file ? 1024 : 4096}
            required={!file}
            disabled={busy || !canReply}
            className="min-h-16 text-[13px]"
            onKeyDown={(e) => {
              if (slashMatches.length) {
                if (e.key === "ArrowDown") { e.preventDefault(); setPick((p) => (p + 1) % slashMatches.length); return; }
                if (e.key === "ArrowUp") { e.preventDefault(); setPick((p) => (p - 1 + slashMatches.length) % slashMatches.length); return; }
                if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); applyReply(slashMatches[pick] ?? slashMatches[0]); return; }
              }
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                if ((body.trim() || file) && canReply && !busy && !uploading) {
                  (e.target as HTMLElement).closest("form")?.requestSubmit();
                }
              }
            }}
          />
          </div>
        ) : (
          <>
            <div className="flex items-center gap-2">
              <select
                aria-label="Approved template"
                required
                value={selected}
                disabled={busy || !templates.data}
                className={selectClass}
                onChange={(e) => {
                  setSelected(e.target.value);
                  const t = templates.data?.find((t) => `${t.name}:${t.language}` === e.target.value);
                  // The first placeholder is almost always the customer's name.
                  setParameters(Array.from({ length: t?.parameterCount || 0 }, (_, i) => (i === 0 ? values?.first_name ?? "" : "")));
                }}
              >
                <option value="">Choose an approved template</option>
                {templates.data?.map((t) => (
                  <option key={`${t.name}:${t.language}`} value={`${t.name}:${t.language}`}>
                    {t.name} · {t.language}
                  </option>
                ))}
              </select>
              <Button type="button" size="sm" variant="ghost" onClick={templates.reload}>Refresh</Button>
            </div>
            {templates.error && <p role="alert" className="text-xs text-danger">{templates.error}</p>}
            {templates.loading && <p role="status" className="text-xs">Loading templates…</p>}
            {templates.data?.length === 0 && (
              <p className="text-xs text-muted-foreground">
                No approved text templates found. Create one in WhatsApp Manager, then refresh.
              </p>
            )}
            {parameters.map((value, index) => (
              <div key={index} className="flex flex-col gap-1">
                <div className="flex items-center justify-between gap-2">
                  <Label htmlFor={`parameter-${index}`}>{`{{${index + 1}}}`}</Label>
                  {values && (
                    <select
                      aria-label={`Fill {{${index + 1}}} from the CRM`}
                      value=""
                      className="bg-transparent text-[11px] text-accent focus:outline-none"
                      onChange={(e) => e.target.value && setParameters((v) => v.map((p, i) => (i === index ? values[e.target.value] : p)))}
                    >
                      <option value="">Fill from CRM…</option>
                      {Object.entries(VARIABLE_LABELS).filter(([k]) => values[k]).map(([k, label]) => (
                        <option key={k} value={k}>{label}: {values[k]}</option>
                      ))}
                    </select>
                  )}
                </div>
                <Input
                  id={`parameter-${index}`}
                  value={value}
                  required
                  maxLength={1024}
                  disabled={busy}
                  onChange={(e) => setParameters((v) => v.map((p, i) => (i === index ? e.target.value : p)))}
                />
              </div>
            ))}
            {preview && (
              <p className="whitespace-pre-wrap break-words border border-border bg-surface-2 p-3 text-sm">{preview}</p>
            )}
            {!thread.whatsappOptIn && (
              <p className="border border-warning/40 bg-warning/5 px-3 py-2 text-xs text-warning">
                WhatsApp opt-in required. <Link href={`/customers/${thread.contactId}`} className="font-medium underline">Record it here</Link>.
              </p>
            )}
            <label className="flex items-start gap-2 text-xs text-muted-foreground">
              <input
                type="checkbox"
                checked={optIn}
                onChange={(e) => setOptIn(e.target.checked)}
                required
                disabled={busy || !thread.whatsappOptIn}
              />
              This customer agreed to receive WhatsApp messages from our business.
            </label>
          </>
        )}
        {error && (
          <p role="alert" className="text-sm text-danger">
            {error}
          </p>
        )}
        <div className="flex items-center justify-end gap-2">
          {costHint && <span className="mr-auto text-[11px] text-muted-foreground">{costHint}</span>}
          <Button
            disabled={
              busy ||
              uploading ||
              (mode === "text"
                ? !canReply || (!body.trim() && !file)
                : !thread.whatsappOptIn || !template || !optIn || parameters.some((p) => !p.trim()))
            }
          >
            <Send className="size-3.5" />
            {busy ? "Sending…" : mode === "template" ? "Send template" : "Send"}
          </Button>
        </div>
      </div>
    </form>
    <QuickRepliesManager open={managing} onOpenChange={setManaging} onChanged={quickReplies.reload} />
    </>
  );
}

function statusLabel(thread: WhatsAppConversation) {
  if (thread.status === "snoozed" && thread.snoozedUntil) return `Snoozed until ${formatDateTime(thread.snoozedUntil)}`;
  if (thread.status === "closed") {
    const reason = CLOSE_REASONS.find((r) => r.value === thread.closedReason)?.label;
    return reason ? `Closed · ${reason}` : "Closed";
  }
  return thread.status === "pending" ? "Pending" : "Open";
}

/** The company's clock today/tomorrow at an hour, as an instant. */
function istAt(daysAhead: number, hour: number) {
  return new Date(istToIso(istDay(new Date(), daysAhead), `${String(hour).padStart(2, "0")}:00`));
}

function snoozeChoices(): { label: string; until: Date }[] {
  const now = Date.now();
  const nextMonday = (() => {
    const today = istWeekday();
    return ((8 - today) % 7) || 7;
  })();
  return [
    { label: "1 hour", until: new Date(now + 3600_000) },
    { label: "3 hours", until: new Date(now + 3 * 3600_000) },
    { label: "Tomorrow, 10 AM", until: istAt(1, 10) },
    { label: "Monday, 10 AM", until: istAt(nextMonday, 10) },
  ];
}

/** Take, snooze, close (with a reason) or reopen; each writes a line in the timeline. */
function ChatActions({ thread, onChanged }: { thread: WhatsAppConversation; onChanged: () => void }) {
  const session = useSession();
  const me = String(session.user.id);
  const canWrite = can(session, "leads:write");
  const [closing, setClosing] = useState(false);
  const [reason, setReason] = useState<CloseReason>("resolved");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  async function setStatus(body: Record<string, unknown>, done: string) {
    setBusy(true);
    try {
      await api(`/whatsapp/conversations/${thread.id}/status`, { method: "PATCH", body: JSON.stringify(body) });
      toast.success(done);
      onChanged();
      return true;
    } catch (e) {
      toast.error(message(e));
      return false;
    } finally {
      setBusy(false);
    }
  }
  async function take() {
    try {
      await api(`/whatsapp/conversations/${thread.id}/assign`, { method: "PATCH", body: JSON.stringify({ userId: Number(me) }) });
      toast.success("This chat is yours now.");
      onChanged();
    } catch (e) {
      toast.error(message(e));
    }
  }
  const takeRef = useRef(take);
  useEffect(() => { takeRef.current = take; });
  useEffect(() => {
    if (!canWrite) return;
    const onTake = () => { if (!thread.assignedUserId) void takeRef.current(); };
    const onClose = () => { if (thread.status !== "closed") setClosing(true); };
    window.addEventListener("janus:chat-take", onTake);
    window.addEventListener("janus:chat-close", onClose);
    return () => {
      window.removeEventListener("janus:chat-take", onTake);
      window.removeEventListener("janus:chat-close", onClose);
    };
  }, [canWrite, thread.assignedUserId, thread.status]);
  if (!canWrite) return null;
  const done = thread.status === "closed" || thread.status === "snoozed";
  return (
    <>
      {!thread.assignedUserId && (
        <Button size="sm" variant="outline" onClick={() => void take()} className="h-7 text-xs">
          <UserPlus className="size-3.5" /> Take it
        </Button>
      )}
      {done ? (
        <Button size="sm" variant="outline" disabled={busy} className="h-7 text-xs" onClick={() => void setStatus({ status: "open" }, "Reopened.")}>
          <RotateCcw className="size-3.5" /> Reopen
        </Button>
      ) : (
        <>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button size="sm" variant="ghost" disabled={busy} className="h-7 text-xs" aria-label="Snooze">
                <AlarmClock className="size-3.5" /> <span className="hidden xl:inline">Snooze</span>
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuLabel className="text-[11px] font-normal text-muted-foreground">Bring it back in…</DropdownMenuLabel>
              {snoozeChoices().map((c) => (
                <DropdownMenuItem
                  key={c.label}
                  onSelect={() => void setStatus({ status: "snoozed", snoozeUntil: c.until.toISOString() }, `Snoozed until ${formatDateTime(c.until.toISOString())}.`)}
                >
                  {c.label}
                </DropdownMenuItem>
              ))}
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => void setStatus({ status: thread.status === "pending" ? "open" : "pending" }, thread.status === "pending" ? "Marked open." : "Marked pending.")}>
                {thread.status === "pending" ? "Mark open" : "Mark pending (waiting on customer)"}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          <Popover open={closing} onOpenChange={setClosing}>
            <PopoverTrigger asChild>
              <Button size="sm" variant="outline" disabled={busy} className="h-7 text-xs">
                <CheckCircle2 className="size-3.5" /> Close
              </Button>
            </PopoverTrigger>
            <PopoverContent align="end" className="w-64">
              <form
                className="flex flex-col gap-2"
                onSubmit={async (e) => {
                  e.preventDefault();
                  if (await setStatus({ status: "closed", reason, note }, "Chat closed.")) {
                    setClosing(false);
                    setNote("");
                  }
                }}
              >
                <Label htmlFor="close-reason" className="text-xs">Why is it closed?</Label>
                <select id="close-reason" className={selectClass} value={reason} onChange={(e) => setReason(e.target.value as CloseReason)}>
                  {CLOSE_REASONS.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
                </select>
                <Input aria-label="Closing note" placeholder="Note (optional)" value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />
                <p className="text-[11px] text-muted-foreground">If the customer writes again, the chat reopens by itself.</p>
                <Button type="submit" size="sm" disabled={busy}>Close chat</Button>
              </form>
            </PopoverContent>
          </Popover>
        </>
      )}
    </>
  );
}

function sentenceCase(status: string) {
  const words = status.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}
