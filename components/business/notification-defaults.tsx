"use client";

import * as React from "react";
import Link from "next/link";
import { Lock, LockOpen } from "lucide-react";
import { toast } from "sonner";
import { Switch } from "@/components/ui/switch";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { GRID, NOTIFICATION_CHANNELS, kindAbout, onOff, type NotificationChannel } from "@/components/settings/notification-prefs-card";

type Channels = { inApp: boolean; push: boolean; email: boolean | null };
type Default = Channels & { kind: string; janusDefault: Channels; locked: NotificationChannel[]; lockable: NotificationChannel[] };
type Defaults = { items: Default[] };

/**
 * The company's CRM notification defaults (Business Settings → Notification defaults): what
 * everyone gets unless they choose otherwise in My account. The bell and the browser can also be
 * kept on for everyone. Needs settings:manage, the same as the server.
 */
export function NotificationDefaults() {
  const session = useSession();
  const allowed = can(session, "settings:manage");
  const loaded = useApi<Defaults>(allowed ? "/notifications/company-defaults" : null);
  const [state, setState] = React.useState<Defaults | null>(null);
  const shown = state ?? loaded.data ?? null;

  if (!allowed) return <p className="text-sm text-muted-foreground">Company notification defaults are set by the Owner and admins. Your own choices are in My account, Notifications.</p>;

  async function send(item: Record<string, unknown>, optimistic: Defaults) {
    const before = shown;
    setState(optimistic);
    try {
      setState(await api<Defaults>("/notifications/company-defaults", { method: "PUT", body: JSON.stringify({ items: [item] }) }));
    } catch (error) {
      setState(before);
      toast.error(message(error));
    }
  }

  function patch(kind: string, change: Partial<Default>) {
    if (!shown) return null;
    return { items: shown.items.map((item) => (item.kind === kind ? { ...item, ...change } : item)) };
  }

  function change(item: Default, channel: NotificationChannel, value: boolean) {
    const next = patch(item.kind, { [channel]: value });
    if (next) void send({ kind: item.kind, [channel]: value }, next);
  }

  function lock(item: Default, channel: NotificationChannel) {
    const locked = item.locked.includes(channel) ? item.locked.filter((c) => c !== channel) : [...item.locked, channel];
    const turningOn = !item.locked.includes(channel);
    // Kept on for everyone means on by default too.
    const next = patch(item.kind, turningOn ? { locked, [channel]: true } : { locked });
    if (next) void send(turningOn ? { kind: item.kind, locked, [channel]: true } : { kind: item.kind, locked }, next);
  }

  return loaded.error && !shown ? <p role="alert" className="text-sm text-danger">The company&rsquo;s defaults could not be read: {loaded.error}</p>
    : !shown ? <p className="text-sm text-muted-foreground">Loading the company&rsquo;s defaults…</p>
    : <div role="table" aria-label="Company notification defaults" className="text-sm">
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
            if (value === null) return <div key={channel.key} role="cell" className="flex justify-center pt-1"><span className="text-xs text-muted-foreground" aria-label={`No email for ${about.title.toLowerCase()}`}>—</span></div>;
            const name = `Company default, ${channel.label.toLowerCase()}: ${about.title}`;
            const isLocked = item.locked.includes(channel.key);
            const janus = item.janusDefault[channel.key];
            return <div key={channel.key} role="cell" className="flex flex-col items-center gap-1">
              <Switch aria-label={name} checked={value} disabled={isLocked} onCheckedChange={(on) => change(item, channel.key, on)} />
              {item.lockable.includes(channel.key)
                ? <button type="button" aria-pressed={isLocked} aria-label={`${isLocked ? "Stop keeping" : "Keep"} ${channel.label.toLowerCase()} on for everyone: ${about.title.toLowerCase()}`} title={isLocked ? "Kept on for everyone: nobody can switch it off. Click to let people choose." : "Let people choose. Click to keep it on for everyone."} onClick={() => lock(item, channel.key)} className={`inline-flex items-center gap-0.5 text-[10px] font-medium leading-4 hover:underline ${isLocked ? "text-accent" : "text-muted-foreground"}`}>
                  {isLocked ? <Lock className="size-2.5" aria-hidden /> : <LockOpen className="size-2.5" aria-hidden />}{isLocked ? "Locked" : "Lock"}
                </button>
                : <span className="text-[10px] leading-4 text-muted-foreground" title={`Janus default: ${onOff(janus)}`}>{value === janus ? "Janus" : "Changed"}</span>}
            </div>;
          })}
        </div>;
      })}
      <p className="mt-3 text-xs leading-5 text-muted-foreground">Each switch is what everyone in this company gets unless they choose otherwise in My account, Notifications; a change here reaches everyone who has not. Lock keeps the bell or the browser notification on for everyone, whatever they chose; email is always each person&rsquo;s own call. Browser notifications reach only browsers each person allowed, and emails only verified sign-in addresses. Every change is in the <Link href="/audit?workspace=business" className="font-medium text-accent hover:underline">audit log</Link>.</p>
    </div>;
}
