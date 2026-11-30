"use client";

import * as React from "react";
import { toast } from "sonner";
import { SectionCard } from "@/components/settings/section-ui";
import { Switch } from "@/components/ui/switch";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";

type Pref = { kind: string; inApp: boolean; push: boolean; email: boolean | null };
type Prefs = { items: Pref[]; saved: boolean };
type Channel = "inApp" | "push" | "email";

const KINDS: Record<string, { title: string; text: string }> = {
  lead_assigned: { title: "A lead is given to you", text: "By a colleague, a lead source or the rotation." },
  quote_viewed: { title: "Your quote is opened", text: "The customer opens the quote link you sent." },
  quote_accepted: { title: "Your quote is accepted", text: "The customer accepts it online." },
  quote_declined: { title: "Your quote is declined", text: "The customer declines it online." },
  customer_waiting: { title: "A customer is waiting for your reply", text: "A chat assigned to you, or your lead's, has a new message. Shown and sent from the chat itself, so there is no email for it." },
};
const CHANNELS: Array<{ key: Channel; label: string }> = [
  { key: "inApp", label: "Bell" },
  { key: "push", label: "Browser" },
  { key: "email", label: "Email" },
];

/**
 * Your own CRM notification choices in this company: for each kind, the bell (and the
 * Notifications page), a browser notification, or an email. Saved on the server, on every device.
 */
export function NotificationPrefsCard() {
  const prefs = useApi<Prefs>("/notifications/preferences");
  const [items, setItems] = React.useState<Pref[] | null>(null);
  const shown = items ?? prefs.data?.items ?? null;

  async function change(kind: string, channel: Channel, value: boolean) {
    const current = shown?.find((item) => item.kind === kind);
    if (!current || !shown) return;
    const next = { ...current, [channel]: value };
    const before = shown;
    setItems(shown.map((item) => (item.kind === kind ? next : item)));
    try {
      const saved = await api<Prefs>("/notifications/preferences", { method: "PUT", body: JSON.stringify({ items: [next] }) });
      setItems(saved.items);
    } catch (error) {
      setItems(before);
      toast.error(message(error));
    }
  }

  return <SectionCard title="CRM notifications" description="What reaches you about your leads, quotes and chats in this company, and where. Only you see and change these.">
    {prefs.error && !shown ? <p role="alert" className="text-sm text-danger">Your choices could not be read: {prefs.error}</p>
      : !shown ? <p className="text-sm text-muted-foreground">Loading your choices…</p>
      : <div role="table" aria-label="CRM notifications" className="text-sm">
        <div role="row" className="grid grid-cols-[minmax(0,1fr)_repeat(3,3.25rem)] items-end gap-x-1 border-b border-border pb-2 sm:grid-cols-[minmax(0,1fr)_repeat(3,4.5rem)]">
          <span role="columnheader" className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">When</span>
          {CHANNELS.map((channel) => <span key={channel.key} role="columnheader" className="text-center text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{channel.label}</span>)}
        </div>
        {shown.map((item) => {
          const about = KINDS[item.kind] ?? { title: item.kind.replaceAll("_", " "), text: "" };
          return <div key={item.kind} role="row" className="grid grid-cols-[minmax(0,1fr)_repeat(3,3.25rem)] items-center gap-x-1 border-b border-border py-3 last:border-b-0 sm:grid-cols-[minmax(0,1fr)_repeat(3,4.5rem)]">
            <div role="rowheader" className="min-w-0 pr-2"><p className="font-medium">{about.title}</p>{about.text && <p className="mt-0.5 text-xs leading-5 text-muted-foreground">{about.text}</p>}</div>
            {CHANNELS.map((channel) => {
              const value = item[channel.key];
              return <div key={channel.key} role="cell" className="flex justify-center">
                {value === null ? <span className="text-xs text-muted-foreground" aria-label={`No email for ${about.title.toLowerCase()}`}>—</span>
                  : <Switch aria-label={`${channel.label}: ${about.title}`} checked={value} onCheckedChange={(on) => void change(item.kind, channel.key, on)} />}
              </div>;
            })}
          </div>;
        })}
        <p className="mt-3 text-xs leading-5 text-muted-foreground">Bell: the bell in the top bar and the Notifications page. Browser: a notification on every browser you allowed below, even with Janus closed. Email: one email to your sign-in address each time, once that address is verified. Switching the bell off hides that kind from it; switching it back on shows them again.</p>
      </div>}
  </SectionCard>;
}
