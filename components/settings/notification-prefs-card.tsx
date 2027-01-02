"use client";

import * as React from "react";
import { Lock } from "lucide-react";
import { toast } from "sonner";
import { SectionCard } from "@/components/settings/section-ui";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";

export type NotificationChannel = "inApp" | "push" | "email";
type Channels = { inApp: boolean; push: boolean; email: boolean | null };
type Pref = Channels & { kind: string; companyDefault: Channels; ownChoice: NotificationChannel[]; locked: NotificationChannel[] };
type Prefs = { items: Pref[]; saved: boolean };

export const NOTIFICATION_KINDS: Record<string, { title: string; text: string }> = {
  lead_assigned: { title: "A lead is given to you", text: "By a colleague, a lead source or the rotation." },
  quote_viewed: { title: "Your quote is opened", text: "The customer opens the quote link you sent." },
  quote_accepted: { title: "Your quote is accepted", text: "The customer accepts it online." },
  quote_declined: { title: "Your quote is declined", text: "The customer declines it online." },
  automation: { title: "A workflow tells you something", text: "A workflow's Notify a person step: a quiet deal, a big lead, a daily digest." },
  workflow_approval: { title: "A workflow run waits for your approval", text: "For people who approve workflows; it opens the run to approve or turn down." },
  email_engaged: { title: "Your email is opened or clicked", text: "The first time a customer opens or clicks an email you sent, from a mail app or browser. Opens a mail privacy proxy or scanner may have made do not count." },
  booking: { title: "A customer books, moves or cancels a meeting", text: "Through one of your booking links; it opens the meeting in Activities." },
  tasks_withdrawn: { title: "Janus closes your follow-ups", text: "When a deal is won or lost, or a lead is lost, the follow-ups you wrote on it are closed; the notice names them and opens the record." },
  task_assigned: { title: "A task is given to you", text: "A colleague plans a call, meeting or task for you, or hands one over; the notice names it, the customer and when it is due." },
  request_decided: { title: "Your request is decided", text: "A purchase requisition you raised is approved or rejected; the notice says by whom and, for a rejection, why." },
  support_ticket: { title: "A support ticket needs you", text: "A ticket is given or escalated to you, or is late. A late ticket nobody holds is told to everyone who works tickets." },
  customer_waiting: { title: "A customer is waiting for your reply", text: "A chat assigned to you, or your lead's, has a new message. Shown and sent from the chat itself, so there is no email for it." },
};
export const NOTIFICATION_CHANNELS: Array<{ key: NotificationChannel; label: string }> = [
  { key: "inApp", label: "Bell" },
  { key: "push", label: "Browser" },
  { key: "email", label: "Email" },
];
export const kindAbout = (kind: string) => NOTIFICATION_KINDS[kind] ?? { title: kind.replaceAll("_", " "), text: "" };
export const onOff = (value: boolean | null) => (value ? "on" : "off");
export const GRID = "grid grid-cols-[minmax(0,1fr)_repeat(3,3.5rem)] gap-x-1 sm:grid-cols-[minmax(0,1fr)_repeat(3,5.5rem)]";

/**
 * Your own CRM notification choices in this company: for each kind, the bell (and the
 * Notifications page), a browser notification, or an email. Each one follows the company's
 * default until you change it; "Reset" follows the company again. Saved on the server.
 */
export function NotificationPrefsCard() {
  const prefs = useApi<Prefs>("/notifications/preferences");
  const [state, setState] = React.useState<Prefs | null>(null);
  const shown = state ?? prefs.data ?? null;

  async function send(items: Array<Record<string, unknown>>, optimistic: Prefs) {
    const before = shown;
    setState(optimistic);
    try {
      setState(await api<Prefs>("/notifications/preferences", { method: "PUT", body: JSON.stringify({ items }) }));
    } catch (error) {
      setState(before);
      toast.error(message(error));
    }
  }

  function change(kind: string, channel: NotificationChannel, value: boolean) {
    if (!shown) return;
    const items = shown.items.map((item) => item.kind !== kind ? item
      : { ...item, [channel]: value, ownChoice: item.ownChoice.includes(channel) ? item.ownChoice : [...item.ownChoice, channel] });
    void send([{ kind, [channel]: value }], { items, saved: true });
  }

  function reset(kind: string, channels: NotificationChannel[]) {
    if (!shown) return;
    const items = shown.items.map((item) => item.kind !== kind && kind !== "*" ? item
      : { ...item, ...Object.fromEntries(channels.map((c) => [c, item.companyDefault[c]])), ownChoice: item.ownChoice.filter((c) => !channels.includes(c)) });
    const body = kind === "*" ? shown.items.map((item) => ({ kind: item.kind, reset: channels })) : [{ kind, reset: channels }];
    void send(body, { items, saved: items.some((item) => item.ownChoice.length > 0) });
  }

  return <SectionCard
    title="CRM notifications"
    description="What reaches you about your leads, quotes and chats in this company, and where. Each one follows your company's default until you change it. Only you see and change your own choices."
    action={shown?.saved ? <Button size="sm" variant="outline" onClick={() => reset("*", ["inApp", "push", "email"])}>Reset all to company default</Button> : undefined}
  >
    {prefs.error && !shown ? <p role="alert" className="text-sm text-danger">Your choices could not be read: {prefs.error}</p>
      : !shown ? <p className="text-sm text-muted-foreground">Loading your choices…</p>
      : <div role="table" aria-label="CRM notifications" className="text-sm">
        <div role="row" className={`${GRID} items-end border-b border-border pb-2`}>
          <span role="columnheader" className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">When</span>
          {NOTIFICATION_CHANNELS.map((channel) => <span key={channel.key} role="columnheader" className="text-center text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{channel.label}</span>)}
        </div>
        {shown.items.map((item) => {
          const about = kindAbout(item.kind);
          return <div key={item.kind} role="row" className={`${GRID} items-start border-b border-border py-3 last:border-b-0`}>
            <div role="rowheader" className="min-w-0 pr-2"><p className="font-medium">{about.title}</p>{about.text && <p className="mt-0.5 text-xs leading-5 text-muted-foreground">{about.text}</p>}</div>
            {NOTIFICATION_CHANNELS.map((channel) => {
              const value = item[channel.key];
              const name = `${channel.label}: ${about.title}`;
              const company = item.companyDefault[channel.key];
              if (value === null) return <div key={channel.key} role="cell" className="flex justify-center pt-1"><span className="text-xs text-muted-foreground" aria-label={`No email for ${about.title.toLowerCase()}`}>—</span></div>;
              if (item.locked.includes(channel.key)) return <div key={channel.key} role="cell" className="flex flex-col items-center gap-1">
                <Switch aria-label={`${name}, kept on by your company`} checked disabled />
                <span className="inline-flex items-center gap-0.5 text-[10px] leading-4 text-muted-foreground" title="Your company keeps this on for everyone. Ask the Owner or an admin to change it."><Lock className="size-2.5" aria-hidden />Company</span>
              </div>;
              const own = item.ownChoice.includes(channel.key);
              return <div key={channel.key} role="cell" className="flex flex-col items-center gap-1">
                <Switch aria-label={name} checked={value} onCheckedChange={(on) => change(item.kind, channel.key, on)} />
                {own
                  ? <button type="button" className="text-[10px] font-medium leading-4 text-accent hover:underline" title={`Reset to company default (${onOff(company)})`} aria-label={`Reset ${channel.label.toLowerCase()} for ${about.title.toLowerCase()} to company default, ${onOff(company)}`} onClick={() => reset(item.kind, [channel.key])}>Reset</button>
                  : <span className="text-[10px] leading-4 text-muted-foreground" title={`Following your company's default (${onOff(company)})`}>Company</span>}
              </div>;
            })}
          </div>;
        })}
        <p className="mt-3 text-xs leading-5 text-muted-foreground">Bell: the bell in the top bar and the Notifications page. Browser: a notification on every browser you allowed below, even with Janus closed. Email: one email to your sign-in address each time, once that address is verified. &ldquo;Company&rdquo; under a switch: it follows your company&rsquo;s default, and changes when the company changes it. &ldquo;Reset&rdquo;: you chose it yourself; reset it to follow the company again. A lock: your company keeps it on for everyone.</p>
      </div>}
  </SectionCard>;
}
