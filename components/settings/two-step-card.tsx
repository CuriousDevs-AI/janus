"use client";

import * as React from "react";
import { toast } from "sonner";
import { Copy, Download, KeyRound, Loader2, ShieldCheck, ShieldOff } from "lucide-react";
import { OtpauthQrCode } from "@/components/settings/otpauth-qr-code";
import { SectionCard, FieldRow } from "@/components/settings/section-ui";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { formatDate } from "@/lib/format";

type Status = { enabled: boolean; enabledAt: string | null; settingUp: boolean; recoveryCodesLeft: number; requiredByCompany: boolean };
type Setup = { secret: string; otpauthUri: string };

/** The key in groups of four, easier to type into an authenticator app. */
const grouped = (secret: string) => secret.replace(/(.{4})/g, "$1 ").trim();

/**
 * Two-step sign-in for the person signed in: switch it on with an authenticator app (Google
 * Authenticator, Microsoft Authenticator, 1Password and the like), keep recovery codes, switch it
 * off. `onEnabled` lets the sign-in gate carry on once it is on.
 */
export function TwoStepCard({ onEnabled }: { onEnabled?: () => void }) {
  const live = useApi<Status>("/me/two-step");
  const status = live.data;
  const [password, setPassword] = React.useState("");
  const [code, setCode] = React.useState("");
  const [setup, setSetup] = React.useState<Setup | null>(null);
  const [codes, setCodes] = React.useState<string[] | null>(null);
  const [mode, setMode] = React.useState<"idle" | "start" | "off" | "renew">("idle");
  const [busy, setBusy] = React.useState(false);

  function reset() { setPassword(""); setCode(""); setMode("idle"); }

  async function run<T>(work: () => Promise<T>, done: (value: T) => void) {
    setBusy(true);
    try { done(await work()); } catch (error) { toast.error(message(error)); } finally { setBusy(false); }
  }

  const start = () => run(() => api<Setup>("/me/two-step/setup", { method: "POST", body: JSON.stringify({ password }) }), (value) => { setSetup(value); setPassword(""); });
  const confirm = () => run(() => api<{ codes: string[] }>("/me/two-step/confirm", { method: "POST", body: JSON.stringify({ code }) }), (value) => { setCodes(value.codes); setSetup(null); reset(); live.reload(); toast.success("Two-step sign-in is on."); });
  const off = () => run(() => api("/me/two-step/disable", { method: "POST", body: JSON.stringify({ password, code }) }), () => { reset(); live.reload(); toast.success("Two-step sign-in is off."); });
  const renew = () => run(() => api<{ codes: string[] }>("/me/two-step/recovery-codes", { method: "POST", body: JSON.stringify({ password, code }) }), (value) => { setCodes(value.codes); reset(); live.reload(); toast.success("New recovery codes made. The old ones no longer work."); });

  function saveCodes() {
    if (!codes) return;
    const blob = new Blob([`Janus recovery codes\nEach works once, in place of the code from your app.\n\n${codes.join("\n")}\n`], { type: "text/plain" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url; link.download = "janus-recovery-codes.txt"; link.click();
    URL.revokeObjectURL(url);
  }

  const badge = status ? status.enabled ? <Badge variant="success">On</Badge> : <Badge variant={status.requiredByCompany ? "warning" : "neutral"}>{status.requiredByCompany ? "Required" : "Off"}</Badge> : null;

  return <SectionCard title="Two-step sign-in" description="After your password, Janus asks for a 6-digit code from an authenticator app on your phone. Someone who learns your password still cannot get in." action={badge ?? undefined}>
    {live.loading ? <p className="text-sm text-muted-foreground">Loading…</p>
      : live.error || !status ? <p className="text-sm text-danger">{live.error ?? "Could not load two-step sign-in."}</p>
      : <div className="flex flex-col gap-4">
        {codes && <div className="border border-warning/50 bg-warning/5 p-4">
          <p className="text-sm font-medium">Save these recovery codes now</p>
          <p className="mt-1 text-xs text-muted-foreground">If you lose your phone, each code signs you in once in place of the app&apos;s code. They are shown only this once.</p>
          <ul className="mt-3 grid grid-cols-2 gap-2 font-mono text-sm sm:grid-cols-5">{codes.map((item) => <li key={item} className="border border-border bg-surface px-2 py-1 text-center">{item}</li>)}</ul>
          <div className="mt-3 flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" onClick={() => { void navigator.clipboard?.writeText(codes.join("\n")); toast.success("Copied."); }}><Copy className="size-3.5" />Copy</Button>
            <Button size="sm" variant="secondary" onClick={saveCodes}><Download className="size-3.5" />Download</Button>
            <Button size="sm" onClick={() => { setCodes(null); onEnabled?.(); }}>I have saved them</Button>
          </div>
        </div>}

        {!status.enabled && !setup && <>
          {status.requiredByCompany && <p className="text-sm text-warning">Your company requires two-step sign-in for everyone. Set it up to carry on using Janus.</p>}
          {mode === "start" ? <form className="grid gap-3 sm:grid-cols-[1fr_auto] sm:items-end" onSubmit={(event) => { event.preventDefault(); if (password) void start(); }}>
            <FieldRow label="Your password"><Input type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} autoFocus /></FieldRow>
            <div className="flex gap-2"><Button type="button" variant="secondary" onClick={reset}>Cancel</Button><Button type="submit" disabled={busy || !password}>{busy ? <Loader2 className="size-3.5 animate-spin" /> : null}Continue</Button></div>
          </form> : <div><Button onClick={() => setMode("start")}><ShieldCheck className="size-3.5" />Set up two-step sign-in</Button></div>}
        </>}

        {setup && <div className="flex flex-col gap-3">
          <div className="flex flex-col gap-4 sm:flex-row sm:items-start">
            <OtpauthQrCode uri={setup.otpauthUri} />
            <ol className="list-inside list-decimal space-y-1 text-sm text-muted-foreground">
              <li>Open an authenticator app on your phone (Google Authenticator, Microsoft Authenticator, Authy or similar) and add an account.</li>
              <li>Scan this QR code with the app.</li>
              <li>Cannot scan? Enter the key below instead, with account name your email and type &quot;time based&quot;, or tap the link if the app is on this device.</li>
              <li>Enter the 6-digit code the app shows.</li>
            </ol>
          </div>
          <div className="flex flex-wrap items-center gap-2 border border-border bg-surface-2 px-3 py-2">
            <code className="break-all font-mono text-sm tracking-wide">{grouped(setup.secret)}</code>
            <Button size="sm" variant="ghost" onClick={() => { void navigator.clipboard?.writeText(setup.secret); toast.success("Key copied."); }}><Copy className="size-3.5" />Copy key</Button>
            <a href={setup.otpauthUri} className="text-xs text-accent hover:underline">Open in an authenticator app on this device</a>
          </div>
          <form className="grid gap-3 sm:grid-cols-[1fr_auto] sm:items-end" onSubmit={(event) => { event.preventDefault(); if (code.length === 6) void confirm(); }}>
            <FieldRow label="Code from the app"><Input inputMode="numeric" autoComplete="one-time-code" maxLength={6} value={code} onChange={(event) => setCode(event.target.value.replace(/\D/g, ""))} placeholder="123456" /></FieldRow>
            <div className="flex gap-2"><Button type="button" variant="secondary" onClick={() => { setSetup(null); reset(); }}>Cancel</Button><Button type="submit" disabled={busy || code.length !== 6}>{busy ? <Loader2 className="size-3.5 animate-spin" /> : <ShieldCheck className="size-3.5" />}Switch on</Button></div>
          </form>
        </div>}

        {status.enabled && <>
          <p className="text-sm text-muted-foreground">On since {status.enabledAt ? formatDate(status.enabledAt) : "—"}. {status.recoveryCodesLeft} of 10 recovery codes left{status.recoveryCodesLeft <= 3 ? ": make new ones soon." : "."}</p>
          {mode === "idle" ? <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" onClick={() => setMode("renew")}><KeyRound className="size-3.5" />Make new recovery codes</Button>
            {!status.requiredByCompany && <Button size="sm" variant="ghost" onClick={() => setMode("off")}><ShieldOff className="size-3.5" />Switch off</Button>}
          </div> : <form className="grid gap-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end" onSubmit={(event) => { event.preventDefault(); if (password && code) void (mode === "off" ? off() : renew()); }}>
            <FieldRow label="Your password"><Input type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} autoFocus /></FieldRow>
            <FieldRow label={mode === "off" ? "Code from the app, or a recovery code" : "Code from the app"}><Input autoComplete="one-time-code" value={code} onChange={(event) => setCode(event.target.value.trim())} /></FieldRow>
            <div className="flex gap-2"><Button type="button" variant="secondary" onClick={reset}>Cancel</Button><Button type="submit" variant={mode === "off" ? "destructive" : "default"} disabled={busy || !password || !code}>{busy ? <Loader2 className="size-3.5 animate-spin" /> : null}{mode === "off" ? "Switch off" : "Make new codes"}</Button></div>
          </form>}
          {status.requiredByCompany && <p className="text-[11px] text-muted-foreground">Your company requires two-step sign-in, so it stays on.</p>}
        </>}
      </div>}
  </SectionCard>;
}
