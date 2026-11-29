"use client";

import * as React from "react";
import Link from "next/link";
import { Bell, BellRing, MessageCircle } from "lucide-react";
import { toast } from "sonner";
import { useSession } from "@/components/auth/session-provider";
import { useWorkspace } from "@/components/layout/workspace-context";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { api } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { can } from "@/lib/permissions";
import { enablePush } from "@/lib/push";
import { cn } from "@/lib/utils";

export type NotificationEvent = { id: string; kind: string; title: string; body: string; link: string; createdAt: string; read: boolean };
export type NotificationPage = { items: NotificationEvent[]; nextBefore: string | null };
export type WaitingReply = { conversationId: string; customer: string; preview: string; at: string | null; link: string };
export type NeedItem = { kind: string; count: number; text: string; severity: "high" | "medium" | "low" | string };
export type NotificationSummary = { unreadEvents: number; waitingReplies: number; needsYou: number; total: number; replies: WaitingReply[]; needs: NeedItem[] };

/** Where each "needs you" item opens: the list, already filtered to those records. */
export const NEED_LINKS: Record<string, string> = {
  overdue: "/activities?bucket=overdue&workspace=crm-sales",
  due_today: "/activities?bucket=today&workspace=crm-sales",
  follow_up: "/leads?followUp=overdue&workspace=crm-sales",
  quiet: "/deals?stale=1&workspace=crm-sales",
  not_contacted: "/leads?stage=new&notContacted=1&workspace=crm-sales",
};
export const needLink = (kind: string) => NEED_LINKS[kind] ?? "/notifications?workspace=crm-sales";

export const severityDot = (severity: string) => cn("mt-1.5 size-2 shrink-0 rounded-full", severity === "high" ? "bg-danger" : severity === "medium" ? "bg-warning" : "bg-muted-foreground");

/** "5 min ago", "3 h ago", then the date, in Indian time. */
export function ago(iso: string) {
  const minutes = Math.round((Date.now() - Date.parse(iso)) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 24 * 60) return `${Math.round(minutes / 60)} h ago`;
  return new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", timeZone: "Asia/Kolkata" });
}

/** Marks one notification read; the bell and page refresh on their own. */
export async function markRead(id: string) {
  await api(`/notifications/${id}/read`, { method: "POST" }).catch(() => undefined);
}

const POLL_MS = 60_000;
let pushChecked = false;

type BrowserPush = "unsupported" | "default" | "granted" | "denied" | "on";

const noSubscribe = () => () => undefined;
const browserPermission = (): BrowserPush =>
  "Notification" in window && "serviceWorker" in navigator && "PushManager" in window ? Notification.permission : "unsupported";

/** "Turn on browser notifications": asks the browser on a click, then saves this browser. */
export function BrowserPushOffer({ className }: { className?: string }) {
  // The server cannot know the browser's permission: it renders nothing and the browser decides.
  const permission = React.useSyncExternalStore(noSubscribe, browserPermission, () => "unsupported" as BrowserPush);
  const [answer, setAnswer] = React.useState<BrowserPush | null>(null);
  const state = answer ?? permission;
  React.useEffect(() => {
    // Allowed before: save this browser again quietly, once per visit, so the server knows it.
    if (permission !== "granted" || pushChecked) return;
    pushChecked = true;
    void enablePush().then((on) => { if (on) setAnswer("on"); }).catch(() => undefined);
  }, [permission]);
  if (state === "unsupported" || state === "on" || state === "granted") return null;
  if (state === "denied") return <p className={cn("text-xs text-muted-foreground", className)}>This browser blocks notifications from Janus. Allow them in its site settings to get them here.</p>;
  return <Button size="sm" variant="outline" className={className} onClick={() => void Notification.requestPermission().then(async (given) => {
    if (given !== "granted") { setAnswer(given); return; }
    const on = await enablePush().catch(() => false);
    setAnswer(on ? "on" : "granted");
    if (on) toast.success("New leads and quote replies will show on this browser too.");
    else toast.error("Browser notifications are not set up on this server yet.");
  })}><BellRing className="size-3.5" aria-hidden />Turn on browser notifications</Button>;
}

/**
 * The bell in the top bar: how many things are waiting for this person (unread notifications,
 * customers waiting for a reply, and what needs them), and a short list of each. Shown to people
 * who work in CRM (leads:read_own); checked every minute while the tab is open and visible.
 */
export function NotificationBell() {
  const session = useSession();
  const allowed = can(session, "leads:read_own");
  if (!allowed) return null;
  return <BellPopover />;
}

function BellPopover() {
  const { workspaceId } = useWorkspace();
  const [open, setOpen] = React.useState(false);
  const summaryApi = useApi<NotificationSummary>("/notifications/unread");
  const eventsApi = useApi<NotificationPage>("/notifications?limit=8");
  const reloadSummary = summaryApi.reload;
  const reloadEvents = eventsApi.reload;
  const load = React.useCallback(() => { reloadSummary(); reloadEvents(); }, [reloadSummary, reloadEvents]);
  const summary = summaryApi.data ?? null;
  const events = eventsApi.data?.items ?? null;
  const error = Boolean(summaryApi.error || eventsApi.error);

  React.useEffect(() => {
    // Checked every minute while the tab is in view, and as soon as it comes back into view.
    const tick = () => { if (document.visibilityState === "visible") load(); };
    const timer = window.setInterval(tick, POLL_MS);
    document.addEventListener("visibilitychange", tick);
    return () => { window.clearInterval(timer); document.removeEventListener("visibilitychange", tick); };
  }, [load]);

  const total = summary?.total ?? 0;
  const markAll = async () => {
    try {
      await api("/notifications/read-all", { method: "POST" });
      load();
    } catch {
      toast.error("Could not mark them read. Try again.");
    }
  };
  const follow = (item: NotificationEvent) => {
    setOpen(false);
    if (!item.read) void markRead(item.id).then(load);
  };
  const ws = workspaceId ? `?workspace=${workspaceId}` : "";

  return <Popover open={open} onOpenChange={(next) => { setOpen(next); if (next) load(); }}>
    <PopoverTrigger asChild>
      <Button variant="ghost" size="icon" className="relative" aria-label={total ? `Notifications, ${total} waiting` : "Notifications"}>
        <Bell className="size-4" />
        {total > 0 && <span className="absolute -right-0.5 -top-0.5 min-w-4 bg-danger px-1 text-center text-[10px] font-semibold leading-4 text-white tabular-nums">{total > 99 ? "99+" : total}</span>}
      </Button>
    </PopoverTrigger>
    <PopoverContent align="end" className="flex max-h-[min(32rem,80vh)] w-[22rem] max-w-[calc(100vw-2rem)] flex-col gap-0 p-0">
      <div className="flex items-center justify-between gap-2 border-b border-border px-3 py-2">
        <span className="text-sm font-semibold">Notifications</span>
        {(summary?.unreadEvents ?? 0) > 0 && <Button size="sm" variant="ghost" onClick={() => void markAll()}>Mark all read</Button>}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {error && !summary ? <p role="alert" className="px-3 py-4 text-sm text-danger">Notifications could not be read. They will be tried again in a minute.</p>
          : !summary || !events ? <p className="px-3 py-4 text-sm text-muted-foreground">Reading your notifications…</p>
          : <>
            {summary.replies.length > 0 && <Section title={`Waiting for your reply (${summary.waitingReplies})`}>
              {summary.replies.map((reply) => <li key={reply.conversationId}><Link href={reply.link} onClick={() => setOpen(false)} className="flex items-start gap-2 px-3 py-2 text-sm hover:bg-surface-2">
                <MessageCircle className="mt-0.5 size-3.5 shrink-0 text-accent" aria-hidden />
                <span className="min-w-0"><span className="block font-medium">{reply.customer} replied</span>{reply.preview && <span className="block truncate text-xs text-muted-foreground">{reply.preview}</span>}</span>
                {reply.at && <span className="ml-auto shrink-0 text-[11px] text-muted-foreground">{ago(reply.at)}</span>}
              </Link></li>)}
            </Section>}
            {summary.needs.length > 0 && <Section title="Needs you">
              {summary.needs.map((need) => <li key={need.kind}><Link href={needLink(need.kind)} onClick={() => setOpen(false)} className="flex items-start gap-2 px-3 py-2 text-sm hover:bg-surface-2"><span className={severityDot(need.severity)} aria-hidden />{need.text}</Link></li>)}
            </Section>}
            <Section title="Recent">
              {events.length === 0 ? <li className="px-3 py-2 text-sm text-muted-foreground">Nothing yet. You will see leads given to you and replies to your quotes here.</li>
                : events.map((item) => <li key={item.id}><Link href={item.link} onClick={() => follow(item)} className="flex items-start gap-2 px-3 py-2 text-sm hover:bg-surface-2">
                  <span className={cn("mt-1.5 size-2 shrink-0 rounded-full", item.read ? "bg-transparent" : "bg-accent")} aria-hidden />
                  <span className="min-w-0"><span className={cn("block", !item.read && "font-medium")}>{item.title}</span>{item.body && <span className="block truncate text-xs text-muted-foreground">{item.body}</span>}</span>
                  <span className="ml-auto shrink-0 text-[11px] text-muted-foreground">{ago(item.createdAt)}</span>
                </Link></li>)}
            </Section>
          </>}
      </div>
      <div className="flex flex-col gap-2 border-t border-border px-3 py-2">
        <Link href={`/notifications${ws}`} onClick={() => setOpen(false)} className="text-sm text-accent hover:underline">See all notifications</Link>
        <BrowserPushOffer className="self-start" />
      </div>
    </PopoverContent>
  </Popover>;
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return <section className="border-b border-border py-1 last:border-b-0">
    <h3 className="px-3 pb-1 pt-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{title}</h3>
    <ul>{children}</ul>
  </section>;
}
