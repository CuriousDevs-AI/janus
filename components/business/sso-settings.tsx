"use client";

import * as React from "react";
import { toast } from "sonner";
import { Check, Copy, KeyRound, Loader2, Plus, RefreshCw, Trash2 } from "lucide-react";
import { SectionCard, SettingRow } from "@/components/settings/section-ui";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useSession } from "@/components/auth/session-provider";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { roleLabel } from "@/lib/access";
import { timeAgo } from "@/lib/stores/session-store";

type Domain = { id: string; domain: string; verified: boolean; verifiedAt: string | null; lastCheckedAt: string | null; lastError: string; txtName: string; txtValue: string };
type ScimToken = { id: string; label: string; hint: string; createdAt: string; lastUsedAt: string | null };
type Sso = {
  provider: "none" | "google" | "microsoft" | "saml";
  enabled: boolean;
  allowPassword: boolean;
  jitEnabled: boolean;
  jitRole: string;
  microsoftTenantId: string;
  saml: { spEntityId: string; acsUrl: string; spMetadataUrl: string; idpEntityId: string; idpSsoUrl: string; idpMetadataUrl: string; certificates: { expiresAt: string; daysLeft: number }[] };
  domains: Domain[];
  googleReady: boolean;
  microsoftReady: boolean;
  redirectUri: string;
  missing: string[];
  canEdit: boolean;
  canRequire: boolean;
  canManageScim: boolean;
  scimBaseUrl: string;
  scimTokens: ScimToken[];
};
type Role = { id: string; name: string };

const PROVIDERS = [
  ["none", "Not set up"],
  ["google", "Google Workspace"],
  ["microsoft", "Microsoft Entra ID"],
  ["saml", "SAML 2.0 (Okta, OneLogin, JumpCloud, ADFS…)"],
] as const;

function CopyField({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = React.useState(false);
  return <div className="flex flex-col gap-1">
    <span className="text-[11.5px] text-muted-foreground">{label}</span>
    <div className="flex items-center gap-2">
      <code className="min-w-0 flex-1 truncate border border-border bg-surface-2 px-2 py-1.5 font-mono text-xs" title={value}>{value || "—"}</code>
      <Button size="sm" variant="ghost" aria-label={`Copy ${label}`} disabled={!value} onClick={() => {
        void navigator.clipboard.writeText(value).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }, () => toast.error("Copy did not work. Select the text and copy it."));
      }}>{copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}</Button>
    </div>
  </div>;
}

/**
 * Single sign-on for the company: people sign in with their Google Workspace, Microsoft Entra or
 * SAML account, found by their work email's verified domain. Admins keep the domains and who joins;
 * only the Owner, with her password, chooses the identity provider, switches it on and can make it
 * required (Owners always keep their password, the way back in).
 */
export function SsoCards() {
  const live = useApi<Sso>("/security/sso");
  const roles = useApi<Role[]>("/roles");
  const [saving, setSaving] = React.useState(false);
  const [confirming, setConfirming] = React.useState<Confirming | null>(null);
  const sso = live.data;

  async function save(patch: Record<string, unknown>, done: string) {
    setSaving(true);
    try {
      await api<Sso>("/security/sso", { method: "PATCH", body: JSON.stringify(patch) });
      live.reload();
      toast.success(done);
      return true;
    } catch (error) { toast.error(message(error)); return false; } finally { setSaving(false); }
  }

  // The identity provider can sign anyone in, so choosing it asks for the Owner's password again.
  function saveConfirmed(patch: Record<string, unknown>, done: string) {
    return new Promise<boolean>((settle) => setConfirming({ patch, done, settle }));
  }

  if (live.loading) return <SectionCard title="Single sign-on"><p className="text-sm text-muted-foreground">Loading…</p></SectionCard>;
  if (live.error || !sso) return <SectionCard title="Single sign-on"><p className="text-sm text-danger">{live.error ?? "Could not load single sign-on."}</p></SectionCard>;
  const edit = sso.canEdit && !saving;
  const choose = edit && sso.canRequire;
  const waiting = (sso.provider === "google" && !sso.googleReady) || (sso.provider === "microsoft" && !sso.microsoftReady);

  return <>
    <SectionCard title="Single sign-on" description="Let your people sign in with their work account from Google Workspace, Microsoft Entra ID or any SAML 2.0 identity provider, and leave Janus the day they leave your directory.">
      <SettingRow label="How your people sign in" description={sso.canRequire ? "Choose your company's identity provider. Nothing changes for anyone until single sign-on is switched on." : "Only the Owner can choose the identity provider."}>
        <Select value={sso.provider} disabled={!choose || sso.enabled} onValueChange={(value) => void saveConfirmed({ provider: value }, "Saved.")}>
          <SelectTrigger className="w-60 shrink-0"><SelectValue /></SelectTrigger>
          <SelectContent>{PROVIDERS.map(([value, label]) => <SelectItem key={value} value={value}>{label}</SelectItem>)}</SelectContent>
        </Select>
      </SettingRow>
      {sso.enabled && <p className="mb-2 text-[11.5px] text-muted-foreground">Switch single sign-on off to change the provider.</p>}

      {waiting && <div className="my-3 border border-warning/30 bg-warning-muted p-3 text-sm">
        <p className="font-medium text-warning">Waiting for setup on this Janus server</p>
        <p className="mt-1 text-[12px] text-muted-foreground">Sign-in with {sso.provider === "google" ? "Google Workspace" : "Microsoft Entra ID"} needs Janus&apos;s own {sso.provider === "google" ? "Google" : "Microsoft"} sign-in app, which whoever runs Janus has not added yet. They add it with this redirect address; until then, single sign-on cannot be switched on. SAML works without it.</p>
        <div className="mt-2"><CopyField label="Redirect address to register" value={sso.redirectUri} /></div>
      </div>}

      {sso.provider === "google" && !waiting && <p className="my-3 text-[12px] text-muted-foreground">People pick their Google account; only accounts of your verified domains&apos; Google Workspace are let in.</p>}
      {sso.provider === "microsoft" && <MicrosoftTenant sso={sso} edit={choose} save={saveConfirmed} />}
      {sso.provider === "saml" && <SamlSetup sso={sso} edit={choose} save={saveConfirmed} />}

      <Domains sso={sso} reload={live.reload} />

      <div className="mt-4 border-t border-border pt-2">
        <SettingRow label="Use single sign-on" description={sso.missing.length ? "Finish the steps below first." : "People choose Continue with SSO on the sign-in page and use their work email."}>
          <Switch checked={sso.enabled} disabled={!edit || (!sso.enabled && (!sso.canRequire || sso.missing.length > 0))} onCheckedChange={(checked) => {
            if (!checked && !window.confirm("Switch single sign-on off? People sign in with their Janus password again; anyone who never set one uses Forgot password.")) return;
            void (checked ? saveConfirmed : save)({ enabled: checked }, checked ? "Single sign-on is on." : "Single sign-on is off.");
          }} />
        </SettingRow>
        <SettingRow label="Require single sign-on" description={sso.canRequire ? "Passwords stop working for everyone but Owners, who keep theirs as the way back in if your identity provider is down. Anyone signed in with a password is signed out." : "Only the Owner can require single sign-on."}>
          <Switch checked={!sso.allowPassword} disabled={!sso.canRequire || saving} onCheckedChange={(checked) => {
            if (checked && !window.confirm("Require single sign-on? Everyone except Owners is signed out now and must sign in through your identity provider.")) return;
            void save({ allowPassword: !checked }, checked ? "Single sign-on is now required." : "Passwords work again.");
          }} />
        </SettingRow>
        <SettingRow label="Add people on their first sign-in" description="Someone in your directory who is not in Janus yet joins this company the first time they sign in, with the role chosen here. Off: they must be invited first.">
          <div className="flex items-center gap-2">
            <Select value={sso.jitRole} disabled={!edit} onValueChange={(value) => void save({ jitRole: value }, "Saved.")}>
              <SelectTrigger className="w-40"><SelectValue /></SelectTrigger>
              <SelectContent>{(roles.data ?? [{ id: "agent", name: "agent" }]).filter((role) => role.name !== "owner").map((role) => <SelectItem key={role.id} value={role.name}>{roleLabel(role.name)}</SelectItem>)}</SelectContent>
            </Select>
            <Switch checked={sso.jitEnabled} disabled={!edit} onCheckedChange={(checked) => void save({ jitEnabled: checked }, checked ? "New people join on their first sign-in." : "New people must be invited first.")} />
          </div>
        </SettingRow>
      </div>

      {sso.missing.length > 0 && <div className="mt-3 border-t border-border pt-3">
        <p className="text-sm font-medium">Before single sign-on can be switched on</p>
        <ul className="mt-1 list-disc pl-5 text-[12px] text-muted-foreground">{sso.missing.map((item) => <li key={item}>{item}</li>)}</ul>
      </div>}
    </SectionCard>
    {sso.canManageScim && <ScimCard sso={sso} reload={live.reload} />}
    <ConfirmDialog key={confirming ? "open" : "closed"} confirming={confirming} save={save} onClose={() => setConfirming(null)} />
  </>;
}

type Save = (patch: Record<string, unknown>, done: string) => Promise<boolean>;
type Confirming = { patch: Record<string, unknown>; done: string; settle: (saved: boolean) => void };

function ConfirmDialog({ confirming, save, onClose }: { confirming: Confirming | null; save: Save; onClose: () => void }) {
  const session = useSession();
  const twoStep = Boolean(session.twoStep?.enabled);
  const [password, setPassword] = React.useState("");
  const [code, setCode] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  function close(saved: boolean) {
    confirming?.settle(saved);
    onClose();
  }
  async function confirm() {
    if (!confirming) return;
    setBusy(true);
    const saved = await save({ ...confirming.patch, password, code }, confirming.done);
    setBusy(false);
    if (saved) close(true);
  }
  return <Dialog open={confirming !== null} onOpenChange={(open) => { if (!open) close(false); }}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Confirm it is you</DialogTitle>
        <DialogDescription>The identity provider can sign in anyone on your domains, Owners included. Enter your password to change it.</DialogDescription>
      </DialogHeader>
      <form className="flex flex-col gap-3" onSubmit={(event) => { event.preventDefault(); void confirm(); }}>
        <label className="flex flex-col gap-1 text-sm">Your password<Input type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} autoFocus /></label>
        {twoStep && <label className="flex flex-col gap-1 text-sm">Code from your authenticator app<Input inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(event) => setCode(event.target.value)} /></label>}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => close(false)}>Cancel</Button>
          <Button type="submit" disabled={busy || !password || (twoStep && !code)}>{busy && <Loader2 className="animate-spin" />}Confirm</Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>;
}

function MicrosoftTenant({ sso, edit, save }: { sso: Sso; edit: boolean; save: Save }) {
  const [value, setValue] = React.useState(sso.microsoftTenantId);
  return <div className="my-3 flex flex-col gap-1.5">
    <span className="text-[12px] text-muted-foreground">Your Microsoft Entra tenant ID (Entra admin centre → Overview). Only accounts in this directory are let in.</span>
    <div className="flex flex-wrap items-center gap-2">
      <Input aria-label="Entra tenant ID" className="font-mono sm:w-96" placeholder="72f988bf-86f1-41af-91ab-2d7cd011db47" value={value} disabled={!edit} maxLength={64} onChange={(event) => setValue(event.target.value)} />
      {value.trim() !== sso.microsoftTenantId && <Button size="sm" disabled={!edit} onClick={() => void save({ microsoftTenantId: value.trim() }, "Tenant ID saved.")}>Save</Button>}
    </div>
  </div>;
}

function SamlSetup({ sso, edit, save }: { sso: Sso; edit: boolean; save: Save }) {
  const [mode, setMode] = React.useState<"xml" | "url">(sso.saml.idpMetadataUrl ? "url" : "xml");
  const [xml, setXml] = React.useState("");
  const [url, setUrl] = React.useState(sso.saml.idpMetadataUrl);
  const configured = Boolean(sso.saml.idpEntityId);
  return <div className="my-3 flex flex-col gap-4">
    <div>
      <p className="text-sm font-medium">1. Add Janus to your identity provider</p>
      <p className="text-[12px] text-muted-foreground">Create a SAML app in your IdP with these values, or import Janus&apos;s metadata from its URL. Send the email address as the NameID.</p>
      <div className="mt-2 grid gap-2 md:grid-cols-2">
        <CopyField label="ACS URL (reply URL)" value={sso.saml.acsUrl} />
        <CopyField label="Entity ID (audience)" value={sso.saml.spEntityId} />
        <CopyField label="Janus metadata URL" value={sso.saml.spMetadataUrl} />
      </div>
    </div>
    <div>
      <p className="text-sm font-medium">2. Give Janus your identity provider&apos;s metadata</p>
      {configured && <div className="mt-1 flex flex-col gap-0.5 text-[12px] text-muted-foreground">
        <span>Identity provider: <span className="font-mono text-foreground">{sso.saml.idpEntityId}</span></span>
        <span>Sign-in address: <span className="font-mono text-foreground">{sso.saml.idpSsoUrl}</span></span>
        {sso.saml.certificates.map((cert, index) => {
          const days = cert.daysLeft;
          return <span key={index}>Signing certificate {index + 1}: {days < 0 ? <Badge variant="danger">Expired</Badge> : days < 30 ? <Badge variant="warning">Expires in {days} days</Badge> : <>valid until {new Date(cert.expiresAt).toLocaleDateString("en-IN")}</>}</span>;
        })}
      </div>}
      {edit && <div className="mt-2 flex flex-col gap-2">
        <div className="flex gap-2 text-[12px]">
          <Button size="sm" variant={mode === "xml" ? "secondary" : "ghost"} onClick={() => setMode("xml")}>Paste XML</Button>
          <Button size="sm" variant={mode === "url" ? "secondary" : "ghost"} onClick={() => setMode("url")}>Metadata URL</Button>
        </div>
        {mode === "xml"
          ? <Textarea aria-label="IdP metadata XML" rows={5} className="font-mono text-xs" placeholder={'<md:EntityDescriptor entityID="…">…</md:EntityDescriptor>'} value={xml} onChange={(event) => setXml(event.target.value)} />
          : <Input aria-label="IdP metadata URL" placeholder="https://yourcompany.okta.com/app/…/sso/saml/metadata" value={url} maxLength={1000} onChange={(event) => setUrl(event.target.value)} />}
        <div><Button size="sm" disabled={mode === "xml" ? !xml.trim() : !url.trim()} onClick={() => void save(mode === "xml" ? { samlMetadataXml: xml } : { samlMetadataUrl: url.trim() }, "The identity provider's metadata is saved.").then((ok) => { if (ok) setXml(""); })}>{configured ? "Replace metadata" : "Save metadata"}</Button></div>
        <p className="text-[11.5px] text-muted-foreground">Janus checks every sign-in&apos;s signature against the certificate in this metadata. When your IdP changes its certificate, save its new metadata here.</p>
      </div>}
    </div>
  </div>;
}

function Domains({ sso, reload }: { sso: Sso; reload: () => void }) {
  const [domain, setDomain] = React.useState("");
  const [busy, setBusy] = React.useState<string | null>(null);
  async function run(key: string, action: () => Promise<unknown>, done?: string) {
    setBusy(key);
    try { await action(); reload(); if (done) toast.success(done); } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  }
  return <div className="mt-4 border-t border-border pt-3">
    <p className="text-sm font-medium">Your email domains</p>
    <p className="text-[12px] text-muted-foreground">The sign-in page finds your company by the work email&apos;s domain. Prove each domain is yours by adding a TXT record to its DNS (at your domain registrar or DNS host), then check it here.</p>
    <ul className="mt-2 flex flex-col divide-y divide-border">
      {sso.domains.length === 0 && <li className="py-2 text-sm text-muted-foreground">No domains yet.</li>}
      {sso.domains.map((item) => <li key={item.id} className="flex flex-col gap-2 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono text-sm">{item.domain}</span>
          {item.verified ? <Badge variant="success">Verified</Badge> : <Badge variant="warning">Not verified yet</Badge>}
          {!item.verified && item.lastCheckedAt && <span className="text-[11.5px] text-muted-foreground">checked {timeAgo(item.lastCheckedAt)}</span>}
          <span className="flex-1" />
          {sso.canEdit && !item.verified && <Button size="sm" variant="secondary" disabled={busy !== null} onClick={() => void run(`check-${item.id}`, async () => {
            const result = await api<Domain>(`/security/sso/domains/${item.id}/check`, { method: "POST" });
            if (result.verified) toast.success(`${result.domain} is verified.`); else toast.message(result.lastError || "Not verified yet.");
          })}>{busy === `check-${item.id}` ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}Check now</Button>}
          {sso.canEdit && <Button size="sm" variant="ghost" aria-label={`Remove ${item.domain}`} disabled={busy !== null} onClick={() => {
            if (!window.confirm(`Remove ${item.domain}? People with this email domain can no longer use single sign-on.`)) return;
            void run(`remove-${item.id}`, () => api(`/security/sso/domains/${item.id}`, { method: "DELETE" }), `${item.domain} is removed.`);
          }}><Trash2 className="size-3.5" /></Button>}
        </div>
        {!item.verified && <div className="grid gap-2 md:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
          <CopyField label="TXT record name (host)" value={item.txtName === item.domain ? "@" : item.txtName} />
          <CopyField label="TXT record value" value={item.txtValue} />
          {item.lastError && <p className="text-[11.5px] text-muted-foreground md:col-span-2">{item.lastError}</p>}
        </div>}
      </li>)}
    </ul>
    {sso.canEdit && <form className="mt-2 flex flex-wrap items-center gap-2" onSubmit={(event) => {
      event.preventDefault();
      if (!domain.trim()) return;
      void run("add", () => api("/security/sso/domains", { method: "POST", body: JSON.stringify({ domain: domain.trim() }) }).then(() => setDomain("")), "Domain added. Add its TXT record, then check it.");
    }}>
      <Input aria-label="Email domain" placeholder="yourcompany.in" className="sm:w-64" value={domain} maxLength={253} onChange={(event) => setDomain(event.target.value)} />
      <Button size="sm" type="submit" variant="ghost" disabled={busy !== null || !domain.trim()}><Plus className="size-3.5" />Add domain</Button>
    </form>}
  </div>;
}

/** SCIM 2.0: the identity provider adds, updates and switches off members on its own. */
function ScimCard({ sso, reload }: { sso: Sso; reload: () => void }) {
  const [label, setLabel] = React.useState("");
  const [fresh, setFresh] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState<string | null>(null);

  async function create() {
    setBusy("create");
    try {
      const made = await api<ScimToken & { token: string }>("/security/scim-tokens", { method: "POST", body: JSON.stringify({ label: label.trim() }) });
      setFresh(made.token);
      setLabel("");
      reload();
    } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  }
  async function revoke(item: ScimToken) {
    if (!window.confirm(`Revoke "${item.label}"? Your identity provider stops provisioning with it at once.`)) return;
    setBusy(item.id);
    try { await api(`/security/scim-tokens/${item.id}`, { method: "DELETE" }); reload(); toast.success("Token revoked."); } catch (error) { toast.error(message(error)); } finally { setBusy(null); }
  }

  return <SectionCard title="User provisioning (SCIM)" description="Your identity provider (Okta, Microsoft Entra, OneLogin, JumpCloud…) adds people to Janus, keeps their names up to date, and switches them off the moment they leave, which signs them out of every device here. Groups become teams.">
    <div className="grid gap-2 md:grid-cols-2">
      <CopyField label="SCIM base URL (tenant URL)" value={sso.scimBaseUrl} />
      <div className="flex flex-col gap-1 text-[11.5px] text-muted-foreground"><span>Authentication</span><span className="text-foreground">Bearer token (HTTP header), made below</span></div>
    </div>
    <p className="mt-2 text-[11.5px] text-muted-foreground">New people join with the role set under &quot;Add people on their first sign-in&quot; ({roleLabel(sso.jitRole)}), never as Owner. Switching someone off keeps their history; an admin can switch them on again in People &amp; Access.</p>
    {fresh && <div className="mt-3 border border-accent-border bg-accent-muted p-3">
      <p className="text-sm font-medium">Copy this token now. Janus keeps only a fingerprint of it and cannot show it again.</p>
      <div className="mt-2"><CopyField label="New SCIM token" value={fresh} /></div>
      <Button size="sm" variant="ghost" className="mt-2" onClick={() => setFresh(null)}>I have copied it</Button>
    </div>}
    <ul className="mt-3 flex flex-col divide-y divide-border">
      {sso.scimTokens.length === 0 && <li className="py-2 text-sm text-muted-foreground">No tokens yet. Make one to connect your identity provider.</li>}
      {sso.scimTokens.map((item) => <li key={item.id} className="flex flex-wrap items-center gap-2 py-2 text-sm">
        <KeyRound className="size-3.5 text-muted-foreground" aria-hidden />
        <span className="font-medium">{item.label}</span>
        <span className="font-mono text-xs text-muted-foreground">…{item.hint}</span>
        <span className="text-[11.5px] text-muted-foreground">made {timeAgo(item.createdAt)} · {item.lastUsedAt ? `last used ${timeAgo(item.lastUsedAt)}` : "not used yet"}</span>
        <span className="flex-1" />
        <Button size="sm" variant="ghost" disabled={busy !== null} onClick={() => void revoke(item)}>{busy === item.id ? <Loader2 className="size-3.5 animate-spin" /> : null}Revoke</Button>
      </li>)}
    </ul>
    <div className="mt-3 flex flex-wrap items-center gap-2">
      <Input aria-label="Token label" placeholder="Label, like Okta" className="sm:w-56" value={label} maxLength={80} onChange={(event) => setLabel(event.target.value)} />
      <Button size="sm" disabled={busy !== null} onClick={() => void create()}>{busy === "create" ? <Loader2 className="size-3.5 animate-spin" /> : <Plus className="size-3.5" />}Make a token</Button>
    </div>
  </SectionCard>;
}
