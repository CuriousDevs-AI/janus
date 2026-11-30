"use client";
import { useState } from "react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { WhatsAppConnection } from "@/lib/api/types";
import { ConnectNumber } from "@/components/chat/connect-number";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

type Way = "microsoft" | "gmail" | "imap" | "forwarding";
interface EmailWay { provider: Way; name: string; available: boolean; reason: string | null }

const selectClass = "h-8 w-full border border-border bg-surface px-2 text-xs text-foreground focus:border-accent focus:outline-none";

const PRESETS: Record<string, { imap: string; smtp: string; port: string }> = {
  zoho: { imap: "imap.zoho.in", smtp: "smtp.zoho.in", port: "465" },
  gmail: { imap: "imap.gmail.com", smtp: "smtp.gmail.com", port: "587" },
  outlook: { imap: "outlook.office365.com", smtp: "smtp.office365.com", port: "587" },
};

/**
 * Connect an inbox to Chats, the easiest way this server offers first: sign in with Microsoft or
 * Google; or IMAP + SMTP (Zoho Mail, cPanel, an app password); or forward mail to Janus.
 * Sign-ins that are still waiting for Microsoft's or Google's approval say so.
 */
export function EmailConnect({ first, onConnected }: { first: boolean; onConnected: () => void }) {
  const ways = useApi<EmailWay[]>("/plugins/email/ways");
  const [way, setWay] = useState<Way | null>(null);
  const list = ways.data ?? [];
  const chosen = way ?? list.find((w) => w.available)?.provider ?? "imap";
  const current = list.find((w) => w.provider === chosen);

  return (
    <div className="flex flex-col gap-3">
      <div role="tablist" aria-label="How to connect the inbox" className="grid grid-cols-2 gap-1 sm:grid-cols-4">
        {list.map((w) => (
          <button
            key={w.provider}
            type="button"
            role="tab"
            aria-selected={chosen === w.provider}
            onClick={() => setWay(w.provider)}
            className={cn(
              "border px-2 py-1.5 text-left text-[11px] leading-tight",
              chosen === w.provider ? "border-accent bg-accent-muted text-foreground" : "border-border hover:bg-surface-2",
              !w.available && "text-muted-foreground",
            )}
          >
            {w.name}
            {!w.available && <span className="block text-[10px]">Waiting for approval</span>}
          </button>
        ))}
      </div>
      {ways.error && <p role="alert" className="text-xs text-danger">{ways.error}</p>}
      {(chosen === "microsoft" || chosen === "gmail") && current && <SignIn way={current} />}
      {chosen === "imap" && <ImapForm onConnected={onConnected} />}
      {chosen === "forwarding" && <ConnectNumber first={first} onConnected={onConnected} initialWay="email" ways={["email"]} />}
    </div>
  );
}

function SignIn({ way }: { way: EmailWay }) {
  const [busy, setBusy] = useState(false);
  const name = way.provider === "microsoft" ? "Microsoft" : "Google";
  if (!way.available) {
    return (
      <p className="border border-dashed border-border bg-surface-2 p-3 text-xs leading-relaxed text-muted-foreground">
        {way.reason}
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-2 border border-border p-3">
      <p className="text-xs text-muted-foreground">
        {way.provider === "microsoft"
          ? "Sign in with the Microsoft 365 or Outlook.com mailbox (sales@, enquiries@) and allow Janus to read and send its mail. Your IT admin may need to approve Janus for your organisation the first time."
          : "Sign in with the Gmail or Google Workspace mailbox and tick both boxes (read and send) on Google's screen."}{" "}
        Janus reads the inbox every two minutes, files the last seven days now, and never marks mail as read.
      </p>
      <Button
        className="self-start"
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          try {
            const started = await api<{ url: string }>(`/plugins/email/oauth/${way.provider}/start`);
            window.location.assign(started.url);
          } catch (error) {
            toast.error(message(error));
            setBusy(false);
          }
        }}
      >
        {busy ? `Opening ${name}…` : `Sign in with ${name}`}
      </Button>
    </div>
  );
}

function ImapForm({ onConnected }: { onConnected: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState<WhatsAppConnection | null>(null);
  const [hosts, setHosts] = useState({ imap: "", smtp: "", port: "587" });
  const [markRead, setMarkRead] = useState(false);

  if (done) {
    return (
      <div className="flex flex-col gap-2 border border-success/40 bg-success-muted/30 p-3 text-sm">
        <p className="font-medium">{done.displayPhone} is connected.</p>
        <p className="text-xs text-muted-foreground">Janus is reading the last seven days now; new mail shows in Chats within two minutes.</p>
        <Button size="sm" variant="ghost" className="self-start" onClick={() => setDone(null)}>Connect another</Button>
      </div>
    );
  }
  return (
    <form
      className="flex flex-col gap-3 border border-border p-3"
      onSubmit={async (e) => {
        e.preventDefault();
        const form = e.currentTarget;
        const data = Object.fromEntries(new FormData(form)) as Record<string, string>;
        const port = Number(data.smtpPort);
        setBusy(true);
        setError("");
        try {
          const saved = await api<WhatsAppConnection>("/plugins/email/imap", {
            method: "POST",
            body: JSON.stringify({
              label: data.label,
              address: data.address,
              fromName: data.fromName,
              imapHost: data.imapHost,
              imapUsername: data.username,
              smtpHost: data.smtpHost,
              smtpPort: port,
              smtpSecurity: port === 465 ? "ssl" : "starttls",
              smtpUsername: data.username,
              password: data.password,
              markRead,
            }),
          });
          form.reset();
          setDone(saved);
          toast.success("Both logins work. Janus is reading the inbox.");
          onConnected();
        } catch (err) {
          setError(message(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      <p className="text-xs text-muted-foreground">
        For Zoho Mail, your web host&apos;s mail (cPanel) or any mailbox with IMAP. If the mailbox has two-step sign-in
        (Gmail, Outlook.com, Zoho), make an app password in its security settings and use that here.
      </p>
      <div className="flex flex-wrap gap-1.5 text-[11px]">
        <span className="text-muted-foreground">Fill in for:</span>
        {Object.entries({ zoho: "Zoho Mail (India)", gmail: "Gmail app password", outlook: "Outlook / Microsoft 365" }).map(([key, label]) => (
          <button key={key} type="button" className="border border-border px-1.5 py-0.5 hover:bg-surface-2" onClick={() => setHosts(PRESETS[key])}>
            {label}
          </button>
        ))}
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field id="imap-address" label="Email address"><Input id="imap-address" name="address" type="email" required placeholder="sales@yourcompany.in" /></Field>
        <Field id="imap-name" label="Name customers see"><Input id="imap-name" name="fromName" maxLength={120} placeholder="Your Company Sales" /></Field>
        <Field id="imap-host" label="IMAP server (port 993, SSL)">
          <Input id="imap-host" name="imapHost" required value={hosts.imap} onChange={(e) => setHosts({ ...hosts, imap: e.target.value })} placeholder="imap.zoho.in or mail.yourcompany.in" pattern="[A-Za-z0-9.\-]+" />
        </Field>
        <div className="grid grid-cols-[1fr_7rem] gap-2">
          <Field id="imap-smtp" label="SMTP server">
            <Input id="imap-smtp" name="smtpHost" required value={hosts.smtp} onChange={(e) => setHosts({ ...hosts, smtp: e.target.value })} placeholder="smtp.zoho.in" pattern="[A-Za-z0-9.\-]+" />
          </Field>
          <Field id="imap-port" label="Port">
            <select id="imap-port" name="smtpPort" className={selectClass} value={hosts.port} onChange={(e) => setHosts({ ...hosts, port: e.target.value })}>
              <option value="587">587</option>
              <option value="465">465 (SSL)</option>
              <option value="2525">2525</option>
            </select>
          </Field>
        </div>
        <Field id="imap-user" label="Username"><Input id="imap-user" name="username" autoComplete="off" placeholder="Usually the email address" /></Field>
        <Field id="imap-pass" label="Password or app password"><Input id="imap-pass" name="password" type="password" autoComplete="new-password" required /></Field>
        <Field id="imap-label" label="Name in Janus (optional)"><Input id="imap-label" name="label" maxLength={80} placeholder="Sales inbox" /></Field>
      </div>
      <label className="flex items-start gap-2 text-xs">
        <input type="checkbox" className="mt-0.5" checked={markRead} onChange={(e) => setMarkRead(e.target.checked)} />
        <span>Mark mail as read in the mailbox once it is in Janus <span className="text-muted-foreground">(off: the mailbox stays exactly as it is)</span></span>
      </label>
      {error && <p role="alert" className="text-sm text-danger">{error}</p>}
      <Button className="self-start" disabled={busy}>{busy ? "Trying both logins…" : "Check & connect inbox"}</Button>
    </form>
  );
}

function Field({ id, label, children }: { id: string; label: string; children: React.ReactNode }) {
  return (
    <div className="grid gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      {children}
    </div>
  );
}
