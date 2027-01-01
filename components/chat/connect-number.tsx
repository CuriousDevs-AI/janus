"use client";
import { useState } from "react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { WhatsAppConnection, WhatsAppProvider } from "@/lib/api/types";
import { selectClass } from "@/components/lead-sources/connection-form";
import { SecretValue } from "@/components/lead-sources/secret-value";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

export type Way = "facebook" | "provider" | "meta" | "email";

interface SignupConfig { enabled: boolean; appId: string; configId: string; graphVersion: string; limits?: string[] }

/** Embedded Signup session event (WA_EMBEDDED_SIGNUP), as Meta posts it to this window. Version 4
 * names the account waba_id, version 5 messaging_account_ids; a number that stays on the phone may
 * come without its own id, and Janus then asks Meta for it. */
interface SignupEvent {
  type?: string;
  event?: string;
  data?: { waba_id?: string; messaging_account_ids?: string[]; phone_number_id?: string; business_id?: string; current_step?: string; error_message?: string };
}

/** What each provider needs, in the words of its own dashboard (from its API docs). */
const PROVIDERS: {
  value: Exclude<WhatsAppProvider, "meta" | "meta_es">;
  label: string;
  key: string;
  appId?: string;
  host?: boolean;
  secret?: string;
  note: string;
}[] = [
  { value: "360dialog", label: "360dialog", key: "API key (Hub → Channels → API Settings)", note: "Two-way chats, files, templates. Janus sets its webhook for you." },
  { value: "gupshup", label: "Gupshup", key: "App token (starts with sk_)", appId: "App ID", note: "Two-way chats, files, templates. Janus subscribes its webhook for you." },
  { value: "wati", label: "WATI", key: "API token (API → API Tokens)", host: true, note: "Two-way chats, files, templates. Add the webhook address shown after connecting in WATI → Webhooks." },
  { value: "doubletick", label: "DoubleTick", key: "API key (Settings → Developer)", note: "Two-way chats, files, templates. Janus registers its webhook for you." },
  { value: "aisensy", label: "AiSensy", key: "Project API password (Custom App)", appId: "Project ID", secret: "Webhook shared secret (Custom App)", note: "Two-way chats and templates (Pro plan; webhooks need Premium). Files out are not possible through AiSensy's API." },
  { value: "interakt", label: "Interakt", key: "API key (Developer Settings)", note: "Incoming chats only (Advanced plan): Interakt's API cannot send replies. Leads and owners still come into Janus." },
];

declare global {
  interface Window {
    FB?: { init: (o: object) => void; login: (cb: (r: { authResponse?: { code?: string } }) => void, o: object) => void };
    fbAsyncInit?: () => void;
  }
}

function loadFacebook(appId: string, version: string): Promise<void> {
  if (window.FB) return Promise.resolve();
  return new Promise((resolve, reject) => {
    window.fbAsyncInit = () => {
      window.FB!.init({ appId, autoLogAppEvents: true, xfbml: false, version });
      resolve();
    };
    const script = document.createElement("script");
    script.src = "https://connect.facebook.net/en_US/sdk.js";
    script.async = true;
    script.crossOrigin = "anonymous";
    script.onerror = () => reject(new Error("Facebook could not be loaded. Check your connection or ad blocker."));
    document.body.appendChild(script);
  });
}

export function ConnectNumber({ onConnected, first, initialWay = "facebook", ways }: { onConnected: () => void; first: boolean; initialWay?: Way; ways?: Way[] }) {
  const config = useApi<SignupConfig>("/whatsapp/embedded-signup");
  const [way, setWay] = useState<Way>(initialWay);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<WhatsAppConnection | null>(null);
  const [coexist, setCoexist] = useState(false);
  const [label, setLabel] = useState("");
  const [provider, setProvider] = useState<(typeof PROVIDERS)[number]["value"]>("360dialog");
  const chosen = PROVIDERS.find((p) => p.value === provider)!;

  async function facebook() {
    if (!config.data?.enabled) return;
    setBusy(true);
    setError("");
    try {
      await loadFacebook(config.data.appId, config.data.graphVersion);
      // Meta's popup posts the chosen account and number to this window when it finishes.
      // FINISH: a number for the Cloud API; FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING: a number that
      // stays on the WhatsApp Business app (coexistence); CANCEL and ERROR say where and why.
      const ids = new Promise<{ waba: string; phone?: string; business?: string; coexistence: boolean }>((resolve, reject) => {
        const onMessage = (event: MessageEvent) => {
          if (!/^https:\/\/([a-z0-9-]+\.)?facebook\.com$/.test(event.origin)) return;
          let data: SignupEvent;
          try { data = typeof event.data === "string" ? JSON.parse(event.data) : event.data; } catch { return; }
          if (data?.type !== "WA_EMBEDDED_SIGNUP") return;
          window.removeEventListener("message", onMessage);
          const onPhone = data.event === "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING";
          const waba = data.data?.waba_id ?? data.data?.messaging_account_ids?.[0];
          if (data.event?.startsWith("FINISH") && waba && (data.data?.phone_number_id || onPhone)) {
            resolve({
              waba,
              phone: data.data?.phone_number_id,
              business: data.data?.business_id,
              coexistence: onPhone,
            });
          } else if (data.event === "ERROR") {
            reject(new Error(`Facebook reported a problem: ${data.data?.error_message || "the sign-up did not finish"}. Nothing was connected.`));
          } else if (data.event === "FINISH_ONLY_WABA") {
            reject(new Error("The business account was shared but no number was picked. Connect again and choose a number."));
          } else {
            reject(new Error(`The Facebook window was closed before a number was chosen${data.data?.current_step ? ` (at ${data.data.current_step.replace(/_/g, " ").toLowerCase()})` : ""}.`));
          }
        };
        window.addEventListener("message", onMessage);
      });
      const code = await new Promise<string>((resolve, reject) => {
        window.FB!.login(
          (response) => (response.authResponse?.code ? resolve(response.authResponse.code) : reject(new Error("Facebook sign-in was cancelled."))),
          {
            config_id: config.data!.configId,
            response_type: "code",
            override_default_response_type: true,
            extras: { setup: {}, sessionInfoVersion: "3", ...(coexist ? { featureType: "whatsapp_business_app_onboarding" } : {}) },
          },
        );
      });
      const { waba, phone, business, coexistence } = await ids;
      const saved = await api<WhatsAppConnection>("/whatsapp/embedded-signup", {
        method: "POST",
        body: JSON.stringify({
          code,
          wabaId: waba,
          ...(phone ? { phoneNumberId: phone } : {}),
          coexistence: coexistence || coexist,
          label,
          ...(business && /^[0-9]{1,40}$/.test(business) ? { businessId: business } : {}),
        }),
      });
      setResult(saved);
      toast.success(`${saved.displayPhone} is connected.`);
      onConnected();
    } catch (e) {
      setError(e instanceof Error && !("code" in e) ? e.message : message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="flex flex-col gap-4 border border-border p-4">
      <div>
        <h2 className="text-sm font-semibold">{first ? "Connect your WhatsApp number" : "Add another number"}</h2>
        <p className="mt-1 text-xs text-muted-foreground">
          Each number can feed its own pipeline and team. Already on AiSensy, WATI, Interakt or another provider?
          You can keep it there.
        </p>
      </div>
      <div className="flex flex-wrap gap-1" role="tablist" aria-label="How to connect">
        {([
          ["facebook", "Connect with Facebook"],
          ["provider", "Through your provider"],
          ["meta", "Meta Cloud API (own app)"],
          ["email", "Email inbox"],
        ] as const).filter(([key]) => !ways || ways.includes(key)).map(([key, text]) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={way === key}
            onClick={() => { setWay(key); setError(""); setResult(null); }}
            className={cn("border px-3 py-1.5 text-xs font-medium", way === key ? "border-accent bg-accent-muted" : "border-border text-muted-foreground hover:text-foreground")}
          >
            {text}
          </button>
        ))}
      </div>

      <div className="grid gap-1.5 sm:max-w-xs">
        <Label htmlFor="number-label">Name for this number</Label>
        <Input id="number-label" value={label} maxLength={80} placeholder="Sales, Support…" onChange={(e) => setLabel(e.target.value)} />
      </div>

      {way === "facebook" && (
        <div className="flex flex-col gap-3">
          <p className="text-xs leading-relaxed text-muted-foreground">
            Sign in with Facebook, pick your business and number, and you are done: no tokens to copy.
            Works for a new number, a number on the WhatsApp Business app, or one already with another provider
            (Janus is added as a partner; then set Conversation routing to Janus in Meta Business Suite).
          </p>
          <label className="flex items-start gap-2 text-xs">
            <input type="checkbox" checked={coexist} onChange={(e) => setCoexist(e.target.checked)} className="mt-0.5" />
            <span>
              Keep using the WhatsApp Business app on this phone too. Chats typed on the phone appear in Janus.
              (Facebook asks which number you use; Janus also checks with Meta and never re-registers a number that
              stays on the app.)
            </span>
          </label>
          {config.data?.enabled && (config.data.limits?.length ?? 0) > 0 && (
            <details className="border border-border p-2 text-xs text-muted-foreground">
              <summary className="cursor-pointer font-medium text-foreground">More than one number, and Meta&apos;s limits</summary>
              <ul className="mt-2 list-disc space-y-1 pl-4">
                {config.data.limits!.map((line) => <li key={line}>{line}</li>)}
              </ul>
            </details>
          )}
          {config.data && !config.data.enabled ? (
            <p className="border border-dashed border-border p-3 text-xs text-muted-foreground">
              Janus is being approved by Meta for Connect with Facebook (Tech Provider). Until then use your provider
              or your own Meta app.
            </p>
          ) : (
            <Button className="self-start" disabled={busy || !config.data} onClick={() => void facebook()}>
              {busy ? "Waiting for Facebook…" : "Connect with Facebook"}
            </Button>
          )}
        </div>
      )}

      {way === "provider" && (
        <form
          className="flex flex-col gap-3"
          onSubmit={async (e) => {
            e.preventDefault();
            const data = Object.fromEntries(new FormData(e.currentTarget)) as Record<string, string>;
            setBusy(true);
            setError("");
            try {
              const saved = await api<WhatsAppConnection>("/whatsapp/numbers/provider", {
                method: "POST",
                body: JSON.stringify({
                  provider,
                  label,
                  apiKey: data.apiKey,
                  phone: data.phone,
                  ...(data.appId ? { appId: data.appId } : {}),
                  ...(data.apiHost ? { apiHost: data.apiHost } : {}),
                  ...(data.webhookSecret ? { webhookSecret: data.webhookSecret } : {}),
                }),
              });
              setResult(saved);
              e.currentTarget?.reset?.();
              toast.success(`${chosen.label} number connected.`);
              onConnected();
            } catch (err) {
              setError(message(err));
            } finally {
              setBusy(false);
            }
          }}
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="grid gap-1.5">
              <Label htmlFor="provider">Provider</Label>
              <select id="provider" className={selectClass} value={provider} onChange={(e) => { setProvider(e.target.value as typeof provider); setResult(null); }}>
                {PROVIDERS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
              </select>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="provider-phone">WhatsApp number</Label>
              <Input id="provider-phone" name="phone" required inputMode="tel" placeholder="+91 98765 43210" pattern="\+?[0-9 ]{8,20}" />
            </div>
            <div className="grid gap-1.5 sm:col-span-2">
              <Label htmlFor="provider-key">{chosen.key}</Label>
              <Input id="provider-key" name="apiKey" type="password" autoComplete="new-password" required minLength={8} maxLength={4096} />
            </div>
            {chosen.appId && (
              <div className="grid gap-1.5">
                <Label htmlFor="provider-app">{chosen.appId}</Label>
                <Input id="provider-app" name="appId" required maxLength={120} pattern="[A-Za-z0-9_.:\-]+" />
              </div>
            )}
            {chosen.host && (
              <div className="grid gap-1.5">
                <Label htmlFor="provider-host">API endpoint (from WATI → API)</Label>
                <Input id="provider-host" name="apiHost" required placeholder="https://live-mt-server.wati.io/123456" />
              </div>
            )}
            {chosen.secret && (
              <div className="grid gap-1.5">
                <Label htmlFor="provider-secret">{chosen.secret}</Label>
                <Input id="provider-secret" name="webhookSecret" type="password" autoComplete="new-password" required />
              </div>
            )}
          </div>
          <p className="text-xs text-muted-foreground">{chosen.note} The key is checked now and stored encrypted.</p>
          <Button className="self-start" disabled={busy}>{busy ? "Checking the key…" : `Connect ${chosen.label} number`}</Button>
        </form>
      )}

      {way === "meta" && <MetaDirectForm label={label} onSaved={(n) => { setResult(n); onConnected(); }} />}
      {way === "email" && <MailboxForm label={label} onSaved={(n) => { setResult(n); onConnected(); }} />}

      {error && <p role="alert" className="text-sm text-danger">{error}</p>}
      {result?.channel === "email" && <ForwardingHelp address={result.callbackUrl} />}
      {result && result.channel !== "email" && (result.verifyToken || (result.provider !== "meta_es" && !result.webhookRegistered)) && (
        <div className="flex flex-col gap-2 border border-accent/40 bg-accent-muted/30 p-3">
          <p className="text-xs font-medium">One more step in {result.providerLabel}</p>
          <SecretValue title="Webhook address" value={result.callbackUrl} />
          {result.verifyToken && (
            <SecretValue
              title={result.provider === "meta" ? "Verify token" : result.provider === "interakt" ? "Webhook secret key" : "Header X-Janus-Webhook-Secret"}
              value={result.verifyToken}
              once
            />
          )}
          <p className="text-xs text-muted-foreground">
            {result.provider === "meta"
              ? "Add both in your Meta app's webhook settings and subscribe to messages."
              : result.provider === "interakt"
                ? "In Interakt → Developer Settings → Webhook, paste the address and this secret, and tick Message received."
                : "Paste the address in the provider's webhook settings (with the header, if it allows custom headers)."}
          </p>
        </div>
      )}
    </section>
  );
}

/** The company's own Meta app: system-user token, app secret, account and number ids. */
function MetaDirectForm({ label, onSaved }: { label: string; onSaved: (n: WhatsAppConnection) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={async (e) => {
        e.preventDefault();
        const form = e.currentTarget;
        setBusy(true);
        setError("");
        try {
          const saved = await api<WhatsAppConnection>("/whatsapp/connection", {
            method: "PUT",
            body: JSON.stringify({ ...Object.fromEntries(new FormData(form)), ...(label ? { label } : {}) }),
          });
          form.reset();
          onSaved(saved);
          toast.success("Credentials checked. Verify the callback in Meta to finish.");
        } catch (err) {
          setError(message(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      <p className="text-xs text-muted-foreground">
        Use a system user access token with WhatsApp messaging and management permissions. Saving again for the same
        number replaces its credentials.
      </p>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="grid gap-1.5">
          <Label htmlFor="waba">WhatsApp Business Account ID</Label>
          <Input id="waba" name="wabaId" inputMode="numeric" pattern="[0-9]{5,40}" autoComplete="off" required />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="phone-id">Phone number ID</Label>
          <Input id="phone-id" name="phoneNumberId" inputMode="numeric" pattern="[0-9]{5,40}" autoComplete="off" required />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="access-token">System user access token</Label>
          <Input id="access-token" name="accessToken" type="password" autoComplete="new-password" required minLength={20} maxLength={4096} />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="app-secret">Meta app secret</Label>
          <Input id="app-secret" name="appSecret" type="password" autoComplete="new-password" required minLength={16} maxLength={256} />
        </div>
      </div>
      {error && <p role="alert" className="text-sm text-danger">{error}</p>}
      <Button className="self-start" disabled={busy}>{busy ? "Checking with Meta…" : "Check credentials & save"}</Button>
    </form>
  );
}

/** A mailbox: replies go out through its own mail server (so they come from the business's
 * address and domain), incoming mail is forwarded to Janus. */
function MailboxForm({ label, onSaved }: { label: string; onSaved: (n: WhatsAppConnection) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [security, setSecurity] = useState<"starttls" | "ssl">("starttls");
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={async (e) => {
        e.preventDefault();
        const form = e.currentTarget;
        const data = Object.fromEntries(new FormData(form)) as Record<string, string>;
        setBusy(true);
        setError("");
        try {
          const saved = await api<WhatsAppConnection>("/whatsapp/numbers/email", {
            method: "POST",
            body: JSON.stringify({
              label,
              address: data.address,
              fromName: data.fromName,
              smtpHost: data.smtpHost,
              smtpPort: Number(data.smtpPort),
              smtpSecurity: security,
              smtpUsername: data.smtpUsername,
              smtpPassword: data.smtpPassword,
            }),
          });
          form.reset();
          onSaved(saved);
          toast.success("Mail server login works. Now forward incoming mail to Janus.");
        } catch (err) {
          setError(message(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      <p className="text-xs text-muted-foreground">
        Customers&apos; emails land in Chats with a lead and an owner, like WhatsApp. Replies are sent through your own
        mail server, from your address. For Gmail or Google Workspace use smtp.gmail.com with an app password; for
        Microsoft 365, smtp.office365.com; for Zoho, smtp.zoho.in.
      </p>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="grid gap-1.5">
          <Label htmlFor="mail-address">Email address</Label>
          <Input id="mail-address" name="address" type="email" required placeholder="sales@yourcompany.in" />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="mail-name">Name customers see</Label>
          <Input id="mail-name" name="fromName" maxLength={120} placeholder="Your Company Sales" />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="smtp-host">SMTP server</Label>
          <Input id="smtp-host" name="smtpHost" required placeholder="smtp.gmail.com" pattern="[A-Za-z0-9.\-]+" />
        </div>
        <div className="grid grid-cols-2 gap-2">
          <div className="grid gap-1.5">
            <Label htmlFor="smtp-port">Port</Label>
            <select
              id="smtp-port"
              name="smtpPort"
              className={selectClass}
              defaultValue="587"
              onChange={(e) => setSecurity(e.target.value === "465" ? "ssl" : "starttls")}
            >
              <option value="587">587 (STARTTLS)</option>
              <option value="465">465 (SSL)</option>
              <option value="2525">2525</option>
              <option value="25">25</option>
            </select>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="smtp-security">Security</Label>
            <select id="smtp-security" className={selectClass} value={security} onChange={(e) => setSecurity(e.target.value as "starttls" | "ssl")}>
              <option value="starttls">STARTTLS</option>
              <option value="ssl">SSL/TLS</option>
            </select>
          </div>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="smtp-user">SMTP username</Label>
          <Input id="smtp-user" name="smtpUsername" autoComplete="off" placeholder="Usually the email address" />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="smtp-pass">SMTP password or app password</Label>
          <Input id="smtp-pass" name="smtpPassword" type="password" autoComplete="new-password" required />
        </div>
      </div>
      {error && <p role="alert" className="text-sm text-danger">{error}</p>}
      <Button className="self-start" disabled={busy}>{busy ? "Trying the mail server…" : "Check & connect mailbox"}</Button>
    </form>
  );
}

/** Where to send incoming mail: any service that posts each message to this address. */
export function ForwardingHelp({ address }: { address: string }) {
  return (
    <div className="flex flex-col gap-2 border border-accent/40 bg-accent-muted/30 p-3 text-xs">
      <p className="font-medium">Forward incoming mail to Janus</p>
      <SecretValue title="Janus mail intake address (keep it private)" value={address} />
      <ul className="list-disc space-y-1 pl-4 text-muted-foreground">
        <li>
          <span className="font-medium text-foreground">Postmark inbound:</span> set this as the inbound webhook URL, then
          forward your address to the Postmark inbound address.
        </li>
        <li>
          <span className="font-medium text-foreground">Cloudflare Email Routing:</span> route the address to a Worker that
          posts the message: <code className="bg-surface-2 px-1">fetch(URL, &#123; method: &quot;POST&quot;, headers: &#123; &quot;Content-Type&quot;: &quot;message/rfc822&quot; &#125;, body: message.raw &#125;)</code>
        </li>
        <li>Any other service that POSTs the raw email (MIME) or Postmark-style JSON to this address works too.</li>
      </ul>
      <p className="text-muted-foreground">Mail up to 25 MB with up to 10 attachments. Auto-replies are shown but never answered.</p>
    </div>
  );
}
