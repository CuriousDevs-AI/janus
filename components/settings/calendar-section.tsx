"use client";

import { useState } from "react";
import { CalendarDays, Copy, Link2, Loader2, RefreshCw, Unplug } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { formatDateTime, formatRelative } from "@/lib/format";
import { SectionCard } from "@/components/settings/section-ui";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

interface CalendarStatus {
  providers: { provider: "google" | "microsoft"; name: string; available: boolean; waiting: string | null }[];
  connection: { provider: string; name: string; accountEmail: string; status: "connected" | "reconnect" | "error"; lastError: string; lastSyncedAt: string | null; busyCount: number } | null;
  feed: { active: boolean; createdAt: string | null; lastUsedAt: string | null; url: string | null };
}

/** My account → Calendar: connect your own Google Calendar or Outlook, or subscribe to a feed. */
export function CalendarSection() {
  const status = useApi<CalendarStatus>("/me/calendar");
  const [busy, setBusy] = useState<string | null>(null);
  const [feedUrl, setFeedUrl] = useState<string | null>(null);
  const data = status.data;

  async function run<T>(key: string, work: () => Promise<T>, done?: (value: T) => void) {
    setBusy(key);
    try {
      const value = await work();
      done?.(value);
      status.reload();
    } catch (err) {
      toast.error(message(err));
    } finally {
      setBusy(null);
    }
  }

  const connect = (provider: string) => run(provider, () => api<{ url: string }>(`/me/calendar/connect/${provider}`, { method: "POST" }), (value) => { window.location.href = value.url; });

  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success("Link copied");
    } catch {
      toast.error("Copy did not work. Select the link and copy it.");
    }
  };

  if (status.loading && !data) return <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" />Loading your calendar…</p>;
  if (status.error || !data) return <p role="alert" className="text-sm text-danger">{status.error ? message(status.error) : "Could not load your calendar."}</p>;

  const conn = data.connection;
  return (
    <div className="flex flex-col gap-5">
      <SectionCard
        title="Your calendar"
        description="Meetings and calls in Janus that have a time go into your calendar, and move or disappear when you change them in Janus. Your busy times are read back, so your booking links never offer a time you are taken. Only you see this connection."
      >
        {conn ? (
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <CalendarDays className="size-4 text-muted-foreground" aria-hidden />
              <span className="text-sm font-medium">{conn.name}</span>
              <span className="text-sm text-muted-foreground">{conn.accountEmail}</span>
              {conn.status === "connected" ? <Badge variant="success">Connected</Badge> : conn.status === "reconnect" ? <Badge variant="warning">Sign in again</Badge> : <Badge variant="danger">Problem</Badge>}
            </div>
            <p className="text-[12px] text-muted-foreground">
              {conn.lastSyncedAt ? `Busy times last read ${formatRelative(conn.lastSyncedAt)} (${formatDateTime(conn.lastSyncedAt)}); ${conn.busyCount} coming up.` : "Reading your busy times for the first time; this takes a few minutes."}
            </p>
            {conn.lastError && <p role="alert" className="border border-warning/40 p-2 text-[12px]">{conn.lastError}</p>}
            <div className="flex flex-wrap gap-2">
              {conn.status === "reconnect" && <Button size="sm" onClick={() => connect(conn.provider)} disabled={!!busy}>Sign in again</Button>}
              {conn.status === "connected" && <Button size="sm" variant="outline" onClick={() => run("sync", () => api("/me/calendar/sync", { method: "POST" }), () => toast.success("Reading your calendar now"))} disabled={!!busy}><RefreshCw className="size-3.5" />Read busy times now</Button>}
              <Button size="sm" variant="outline" onClick={() => run("off", () => api("/me/calendar/disconnect", { method: "POST" }), () => toast.success("Calendar disconnected"))} disabled={!!busy}><Unplug className="size-3.5" />Disconnect</Button>
            </div>
            <p className="text-[11px] text-muted-foreground">Disconnecting stops new changes. Events Janus already added stay in your calendar.</p>
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            {data.providers.map((p) => (
              <div key={p.provider} className="flex flex-col gap-2 border border-border p-3 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex flex-col gap-0.5">
                  <span className="text-sm font-medium">{p.name}</span>
                  {p.waiting ? <span className="text-[12px] text-muted-foreground">{p.waiting}</span> : <span className="text-[12px] text-muted-foreground">Signs in with {p.provider === "google" ? "Google" : "Microsoft"}; Janus may only see and change events on your own calendar.</span>}
                </div>
                <Button size="sm" disabled={!p.available || !!busy} onClick={() => connect(p.provider)}>{busy === p.provider ? <Loader2 className="size-3.5 animate-spin" /> : null}{p.available ? "Connect" : "Waiting for approval"}</Button>
              </div>
            ))}
          </div>
        )}
      </SectionCard>

      <SectionCard
        title="Calendar feed"
        description="Works today with any calendar, no sign-in needed: subscribe to this private link in Google Calendar (Other calendars → From URL), Outlook (Add calendar → Subscribe from web) or Apple Calendar. It shows your Janus to-dos, meetings and calls; calendars refresh it every few hours. Anyone with the link can read it, so keep it to yourself."
      >
        <div className="flex flex-col gap-3">
          {feedUrl ? (
            <div className="flex flex-col gap-2">
              <div className="flex gap-2">
                <Input readOnly value={feedUrl} aria-label="Your calendar feed link" onFocus={(e) => e.currentTarget.select()} />
                <Button size="sm" variant="outline" onClick={() => copy(feedUrl)}><Copy className="size-3.5" />Copy</Button>
              </div>
              <p className="text-[12px] text-muted-foreground">Copy it now: for your safety Janus shows it only once. You can always make a new one.</p>
            </div>
          ) : (
            <p className="text-[12px] text-muted-foreground">
              {data.feed.active
                ? `You have a feed link, made ${formatDateTime(data.feed.createdAt)}${data.feed.lastUsedAt ? `, last read by a calendar ${formatRelative(data.feed.lastUsedAt)}` : ", not read by a calendar yet"}.`
                : "You have no feed link yet."}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button size="sm" onClick={() => run("feed", () => api<{ url: string }>("/me/calendar/feed", { method: "POST" }), (value) => setFeedUrl(value.url))} disabled={!!busy}><Link2 className="size-3.5" />{data.feed.active ? "Make a new link" : "Make my feed link"}</Button>
            {data.feed.active && <Button size="sm" variant="outline" onClick={() => run("feed-off", () => api("/me/calendar/feed", { method: "DELETE" }), () => { setFeedUrl(null); toast.success("Feed link turned off"); })} disabled={!!busy}>Turn off the link</Button>}
          </div>
          {data.feed.active && !feedUrl && <p className="text-[11px] text-muted-foreground">A new link stops the old one working.</p>}
        </div>
      </SectionCard>
    </div>
  );
}
