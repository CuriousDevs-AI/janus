"use client";
import { useState } from "react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { PluginConnection } from "@/lib/api/plugins-types";
import { SecretValue } from "@/components/lead-sources/secret-value";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { formatDateTime } from "@/lib/utils";

const selectClass = "h-8 w-full border border-border bg-surface px-2 text-xs text-foreground focus:border-accent focus:outline-none";

interface MailStatus { provider: string; providerLabel: string; address: string; reads: string; lastSyncAt: string | null; nextSyncAt: string | null; failures: number; problem: string | null; markRead: boolean }

/** How an inbox is connected and when Janus last read it. */
export function MailStatusLine({ connectionId }: { connectionId: string }) {
  const status = useApi<MailStatus>(`/plugins/connections/${connectionId}/mail`);
  if (!status.data) return null;
  const s = status.data;
  return (
    <div className="flex flex-col gap-0.5 border border-border p-2 text-xs">
      <p><span className="font-medium">{s.providerLabel}</span> · {s.address}</p>
      <p className="text-muted-foreground">Reads: {s.reads}{s.markRead ? " · marks mail as read" : " · leaves mail unread"}</p>
      {s.provider !== "forwarding" && (
        <p className="text-muted-foreground">
          {s.lastSyncAt ? `Last read ${formatDateTime(s.lastSyncAt)}` : "Not read yet"}
          {s.nextSyncAt ? ` · next ${formatDateTime(s.nextSyncAt)}` : ""}
        </p>
      )}
      {s.problem && <p className="text-danger">{s.failures} failed tries in a row: {s.problem}</p>}
    </div>
  );
}

interface CallSettings { leadMode: "incoming" | "missed" | "all"; apiSupported: boolean; apiConnected: boolean; apiDetail: string | null; lastPullAt: string | null; pullProblem: string | null }

const MODES: Record<CallSettings["leadMode"], string> = {
  incoming: "Every incoming call from a new number",
  missed: "Only missed calls from a new number",
  all: "Incoming and outgoing calls to new numbers",
};

/** Telephony: which calls make a lead, and the provider's API keys for reading its call log. */
export function CallSettingsPanel({ connection }: { connection: PluginConnection }) {
  const base = `/plugins/connections/${connection.id}/calls`;
  const settings = useApi<CallSettings>(base);
  const [busy, setBusy] = useState(false);

  async function save(body: Record<string, unknown>, done: string) {
    setBusy(true);
    try {
      await api<CallSettings>(base, { method: "PATCH", body: JSON.stringify(body) });
      toast.success(done);
      settings.reload();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  if (!settings.data) return settings.error ? <p role="alert" className="text-xs text-danger">{settings.error}</p> : null;
  const s = settings.data;
  return (
    <div className="flex flex-col gap-3 border border-border p-3">
      <div className="grid gap-1.5">
        <Label htmlFor={`mode-${connection.id}`}>Make a lead from</Label>
        <select
          id={`mode-${connection.id}`}
          className={selectClass}
          value={s.leadMode}
          disabled={busy}
          onChange={(e) => void save({ leadMode: e.target.value }, "Saved.")}
        >
          {Object.entries(MODES).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
        </select>
        <p className="text-[11px] text-muted-foreground">
          Calls from known customers never make a second lead: each call is logged on their open lead with its duration,
          agent and recording, and a missed call becomes a &quot;call back&quot; to-do for the owner.
        </p>
      </div>
      {s.apiSupported && (
        <div className="flex flex-col gap-2 border-t border-border pt-3">
          <p className="text-xs font-medium">Read the call log too {s.apiConnected && <span className="font-normal text-success">· on</span>}</p>
          {s.apiConnected ? (
            <>
              <p className="text-xs text-muted-foreground">
                {s.apiDetail}. Every ten minutes Janus reads calls from the last three hours and files any the webhook missed.
                {s.lastPullAt ? ` Last read ${formatDateTime(s.lastPullAt)}.` : ""}
              </p>
              {s.pullProblem && <p className="text-xs text-danger">{s.pullProblem}</p>}
              <Button size="sm" variant="ghost" className="self-start" disabled={busy} onClick={() => void save({ removeApi: true }, "API keys removed.")}>Remove API keys</Button>
            </>
          ) : connection.plugin === "exotel" ? (
            <ExotelKeys busy={busy} onSave={(keys) => save({ exotel: keys }, "Keys work. Janus reads the call log now.")} />
          ) : (
            <SmartfloToken busy={busy} onSave={(token) => save({ smartflo: { apiToken: token } }, "Token works. Janus reads the call records now.")} />
          )}
        </div>
      )}
    </div>
  );
}

function ExotelKeys({ busy, onSave }: { busy: boolean; onSave: (keys: Record<string, string>) => void }) {
  return (
    <form
      className="grid gap-2 sm:grid-cols-2"
      onSubmit={(e) => {
        e.preventDefault();
        const data = Object.fromEntries(new FormData(e.currentTarget)) as Record<string, string>;
        onSave({ apiKey: data.apiKey.trim(), apiToken: data.apiToken.trim(), accountSid: data.accountSid.trim(), subdomain: data.subdomain });
      }}
    >
      <p className="text-[11px] text-muted-foreground sm:col-span-2">From Exotel → Settings → API (my.exotel.com/apisettings).</p>
      <div className="grid gap-1"><Label htmlFor="exo-key">API key</Label><Input id="exo-key" name="apiKey" required autoComplete="off" /></div>
      <div className="grid gap-1"><Label htmlFor="exo-token">API token</Label><Input id="exo-token" name="apiToken" type="password" required autoComplete="new-password" /></div>
      <div className="grid gap-1"><Label htmlFor="exo-sid">Account SID</Label><Input id="exo-sid" name="accountSid" required autoComplete="off" /></div>
      <div className="grid gap-1">
        <Label htmlFor="exo-sub">Exotel region</Label>
        <select id="exo-sub" name="subdomain" className={selectClass} defaultValue="api.exotel.com">
          <option value="api.exotel.com">Singapore (my.exotel.com)</option>
          <option value="api.in.exotel.com">Mumbai (my.mum1.exotel.com)</option>
        </select>
      </div>
      <Button size="sm" className="self-start" disabled={busy}>{busy ? "Checking…" : "Check & save keys"}</Button>
    </form>
  );
}

function SmartfloToken({ busy, onSave }: { busy: boolean; onSave: (token: string) => void }) {
  const [token, setToken] = useState("");
  return (
    <form className="flex flex-col gap-2" onSubmit={(e) => { e.preventDefault(); onSave(token.trim()); setToken(""); }}>
      <p className="text-[11px] text-muted-foreground">Smartflo → API Connect → API Tokens → create one with the longest expiry. When it expires, this account shows the problem and you add a new one.</p>
      <div className="grid gap-1"><Label htmlFor="sf-token">API token</Label><Input id="sf-token" type="password" required autoComplete="new-password" value={token} onChange={(e) => setToken(e.target.value)} /></div>
      <Button size="sm" className="self-start" disabled={busy}>{busy ? "Checking…" : "Check & save token"}</Button>
    </form>
  );
}

const SAMPLE = {
  event_id: "zap-20261130-0001",
  name: "Asha Rao",
  phone: "+91 98765 43210",
  email: "asha@example.com",
  company: "Rao Traders",
  requirement: "50 office chairs, delivery in Pune",
  campaign: "Diwali offer",
};

const FIELDS: [string, string][] = [
  ["event_id", "Required. A stable id for this lead in your tool (the Zap run or form entry id). Sending the same id again never makes a second lead."],
  ["name", "Customer's name."],
  ["phone", "Mobile number; 10 digits are read as Indian (+91)."],
  ["email", "Email address. A phone or an email is needed."],
  ["company", "Company name; joins or creates the company in Customers."],
  ["requirement", "What they asked for (the message)."],
  ["campaign", "Campaign, ad or form name, for reports and filters."],
];

/** How to send leads from Zapier, Make, Pabbly Connect or your own code. */
export function WebhookDocs({ url, auth, secret }: { url: string; auth: string; secret?: string | null }) {
  const token = secret || "<your token>";
  const body = JSON.stringify(SAMPLE, null, 2);
  const curl = auth === "hmac"
    ? `TS=$(date +%s); KEY=lead-0001; BODY='${JSON.stringify(SAMPLE)}'
SIG=sha256=$(printf '%s' "$TS.$KEY.$BODY" | openssl dgst -sha256 -hmac '${secret || "<signing secret>"}' -hex | sed 's/^.* //')
curl -X POST '${url}' \\
  -H 'Content-Type: application/json' \\
  -H "X-Janus-Timestamp: $TS" -H "Idempotency-Key: $KEY" -H "X-Janus-Signature: $SIG" \\
  --data "$BODY"`
    : `curl -X POST '${url}' \\
  -H 'Content-Type: application/json' \\
  -H 'X-Janus-Token: ${token}' \\
  --data '${JSON.stringify(SAMPLE)}'`;
  return (
    <details className="border border-border p-3 text-xs">
      <summary className="cursor-pointer font-medium">How to send leads (fields, sample, curl)</summary>
      <div className="mt-3 flex flex-col gap-3">
        <ol className="list-decimal space-y-1 pl-4 text-muted-foreground">
          <li>Zapier: add the action <span className="text-foreground">Webhooks by Zapier → POST</span>. Make: <span className="text-foreground">HTTP → Make a request</span>. Pabbly Connect: <span className="text-foreground">API by Pabbly → POST</span>.</li>
          <li>URL: the one above. Payload type / body: <span className="text-foreground">JSON</span>.</li>
          <li>{auth === "hmac" ? "Sign each request: X-Janus-Signature is sha256= and the HMAC-SHA256 of timestamp.key.body with the signing secret; requests older than 5 minutes are refused." : "Add a header named X-Janus-Token with the token shown when you connected (or make a new one above)."}</li>
          <li>Map your tool&apos;s fields to the names below, then use Janus&apos;s <span className="text-foreground">Send a test lead</span> or send one from your tool and watch the sync log.</li>
        </ol>
        <table className="w-full border-collapse">
          <tbody>
            {FIELDS.map(([name, help]) => (
              <tr key={name} className="border-t border-border align-top">
                <td className="py-1 pr-2 font-mono">{name}</td>
                <td className="py-1 text-muted-foreground">{help}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <SecretValue title="Sample JSON body" value={body} />
        <SecretValue title="Try it with curl" value={curl} />
        <p className="text-muted-foreground">Janus answers with a receipt id, and duplicate: true for an event_id it already has. Field names can be changed per CRM in Lead Sources → mapping.</p>
      </div>
    </details>
  );
}
