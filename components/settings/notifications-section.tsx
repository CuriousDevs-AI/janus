"use client";

import * as React from "react";
import Link from "next/link";
import { toast } from "sonner";
import { ArrowRight, BellRing, CalendarClock, Loader2, Mail, Siren } from "lucide-react";
import { SectionCard } from "@/components/settings/section-ui";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { seesPortfolio } from "@/lib/access";
import { enablePush } from "@/lib/pwa/push";
import { can } from "@/lib/permissions";
import { NotificationPrefsCard } from "@/components/settings/notification-prefs-card";
import { formatDateTime } from "@/lib/format";
import { UpgradeAction, usePlanLock } from "@/components/shared/plan-lock";

type Digest = { enabled: boolean; eligible: boolean; nextDueAt: string | null; lastSentAt: string | null };
type Alerts = { enabled: boolean };
const when = (iso: string) => formatDateTime(iso, { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

function Row({ icon: Icon, title, text, children }: { icon: React.ComponentType<{ className?: string }>; title: string; text: React.ReactNode; children?: React.ReactNode }) {
  return <div className="flex flex-wrap items-start gap-3 py-4 first:pt-0 last:pb-0">
    <span className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-md bg-accent-muted text-accent"><Icon className="size-4" /></span>
    <div className="min-w-[200px] flex-1"><p className="text-sm font-medium">{title}</p><div className="mt-0.5 text-xs leading-5 text-muted-foreground">{text}</div></div>
    {children}
  </div>;
}

export function NotificationsSection() {
  const session = useSession();
  const inCrm = can(session, "leads:read_own");
  const hasPortfolio = seesPortfolio(session.tenants);
  const digest = useApi<Digest>(hasPortfolio ? "/portfolio/digest" : null);
  const alerts = useApi<Alerts>(hasPortfolio ? "/portfolio/alerts" : null);
  const [saving, setSaving] = React.useState<string | null>(null);

  async function save(kind: "digest" | "alerts", enabled: boolean) {
    setSaving(kind);
    try {
      await api(`/portfolio/${kind}`, { method: "PUT", body: JSON.stringify({ enabled }) });
      (kind === "digest" ? digest : alerts).reload();
      toast.success(enabled ? "Switched on." : "Switched off.");
    } catch (error) { toast.error(message(error)); } finally { setSaving(null); }
  }

  const digestOn = Boolean(digest.data?.enabled);
  const eligible = hasPortfolio && digest.data?.eligible !== false;
  const alertsOn = Boolean(alerts.data?.enabled);
  // Not in the plan: a switch that is off stays off (one already on can still be turned off).
  const weeklyPlan = usePlanLock("weekly_email");
  const alertsPlan = usePlanLock("red_alerts");
  const digestLock = digestOn ? null : weeklyPlan;
  const alertsLock = alertsOn ? null : alertsPlan;

  return <div className="flex flex-col gap-4">
    {inCrm && <NotificationPrefsCard />}
    <SectionCard title="Emails and alerts" description="What Janus sends you. Each switch is yours alone and works on every device.">
      {(digest.loading || alerts.loading) ? <p className="text-sm text-muted-foreground">Loading your settings…</p> : <div className="divide-y divide-border">
        <Row icon={Mail} title="Monday summary" text={eligible ? <>An email at 9 every Monday morning with last week&apos;s leads, deals won, sales and collections, what customers owe, cash in the bank and filings due.{digestOn && digest.data?.nextDueAt ? ` Next: ${when(digest.data.nextDueAt)}.` : ""}{digest.data?.lastSentAt ? ` Last sent ${when(digest.data.lastSentAt)}.` : ""}</> : "Your role does not include the company's figures, so there is nothing to summarise for you."}>
          {digestLock && eligible ? <UpgradeAction plan={digestLock} /> : saving === "digest" ? <Loader2 className="size-4 animate-spin text-muted-foreground" /> : <Switch aria-label="Monday summary email" checked={digestOn && eligible} disabled={!eligible || digest.error !== undefined} onCheckedChange={(value) => void save("digest", value)} />}
        </Row>
        <Row icon={Siren} title="When a company needs you" text="An email, and a notification in every browser you allowed below, the moment a company you see turns red: customer money long overdue, a loss, cash running short, supplier bills late or a filing missed. Once per problem, not every day.">
          {alertsLock && hasPortfolio ? <UpgradeAction plan={alertsLock} /> : saving === "alerts" ? <Loader2 className="size-4 animate-spin text-muted-foreground" /> : <Switch aria-label="Alert when a company needs you" checked={alertsOn} disabled={!hasPortfolio || alerts.error !== undefined} onCheckedChange={(value) => void save("alerts", value)} />}
        </Row>
        <Row icon={CalendarClock} title="Scheduled reports" text="Reports someone in your business set to email you daily, weekly or monthly. Change them where they are set up.">
          <Button size="sm" variant="outline" asChild><Link href="/analytics?workspace=business&tab=scheduled">Business Reports<ArrowRight className="size-3.5" /></Link></Button>
        </Row>
      </div>}
      {(digest.error || alerts.error) && <p className="mt-3 text-xs text-danger">{digest.error ?? alerts.error}</p>}
    </SectionCard>
    <BrowserCard />
    <SectionCard title="Always sent" description="Emails about your own account, which cannot be switched off.">
      <ul className="grid gap-1 text-sm text-muted-foreground">
        <li>• Links to confirm your email, reset your password or confirm a new sign-in email</li>
        <li>• Invitations to join a business</li>
        <li>• Team announcements addressed to you</li>
      </ul>
    </SectionCard>
  </div>;
}

function BrowserCard() {
  const seen = React.useSyncExternalStore(() => () => {}, () => "Notification" in window && "serviceWorker" in navigator && "PushManager" in window ? Notification.permission : "unsupported", () => "unsupported" as const);
  const [answered, setPermission] = React.useState<NotificationPermission | null>(null);
  const permission = answered ?? seen;
  const [busy, setBusy] = React.useState(false);
  async function turnOn() {
    setBusy(true);
    try {
      const answer = await Notification.requestPermission();
      setPermission(answer);
      if (answer !== "granted") { toast.message("The browser was not allowed to show notifications."); return; }
      const ok = await enablePush();
      if (ok) toast.success("This browser will show Janus notifications, even with Janus closed.");
      else toast.error("This server cannot send browser notifications yet. Emails still arrive.");
    } catch (error) { toast.error(message(error)); } finally { setBusy(false); }
  }
  return <SectionCard title="This browser" description="Leads, quote replies, waiting customers, red alerts and team announcements can also appear as notifications on this computer or phone.">
    <Row icon={BellRing} title={permission === "granted" ? "Notifications are on in this browser" : permission === "denied" ? "This browser blocks Janus notifications" : permission === "unsupported" ? "This browser cannot show notifications" : "Notifications are off in this browser"}
      text={permission === "denied" ? "Allow notifications for this site in the browser's settings (the lock icon beside the address), then reload." : permission === "unsupported" ? "Use Chrome, Edge, Firefox or Safari, or add Janus to the home screen on a phone." : permission === "granted" ? "To stop them, turn notifications off for this site in the browser's settings." : "Each browser and phone is asked separately."}>
      {permission === "default" && <Button size="sm" disabled={busy} onClick={() => void turnOn()}>{busy && <Loader2 className="size-3.5 animate-spin" />}Turn on here</Button>}
    </Row>
  </SectionCard>;
}
