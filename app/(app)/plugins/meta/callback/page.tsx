"use client";
import { Suspense, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { PageHeader } from "@/components/shared/page-header";
import { META_PURPOSE, MetaChannels, MetaPages } from "@/components/plugins/meta-connect";
import { api, message } from "@/lib/api/client";
import { useSetupHeld } from "@/lib/company/use-setup-held";
import type { MetaFinish } from "@/lib/api/meta-types";

const PLUGIN_FOR: Record<string, string> = Object.fromEntries(Object.entries(META_PURPOSE).map(([plugin, purpose]) => [purpose, plugin]));

/**
 * Where Facebook Login for Business sends the admin back (registered in the Meta app as a Valid
 * OAuth Redirect URI). Hands the one-time code and the state to the API once, then shows what was
 * connected: Lead Ads Pages to pick, or the Messenger / Instagram channels made.
 */
export default function MetaCallbackPage() {
  return (
    <div className="flex h-full flex-col">
      <PageHeader title="Connecting Meta" description="Finishing the Facebook sign-in for Plugins." />
      <div className="flex flex-col gap-4 px-4 pb-24 sm:px-6">
        <Suspense fallback={<p role="status" className="text-sm text-muted-foreground">Finishing the Facebook sign-in…</p>}>
          <Finish />
        </Suspense>
      </div>
    </div>
  );
}

function Finish() {
  const params = useSearchParams();
  const code = params.get("code");
  const state = params.get("state");
  const denied = params.get("error_reason") || params.get("error");
  const sent = useRef(false);
  const [result, setResult] = useState<MetaFinish | null>(null);
  const [error, setError] = useState("");
  const held = useSetupHeld();

  useEffect(() => {
    // The code works once: never send it twice (React may run effects twice in development).
    if (sent.current || !code || !state) return;
    sent.current = true;
    api<MetaFinish>("/plugins/meta/finish", { method: "POST", body: JSON.stringify({ code, state }) })
      .then(setResult)
      .catch((e) => setError(message(e)));
  }, [code, state]);

  const back = (plugin?: string) => `/plugins?workspace=business${plugin ? `&plugin=${plugin}` : ""}`;

  if (denied || (!code && !state)) {
    return (
      <div className="flex flex-col gap-3 border border-border p-4 text-sm">
        <p>{denied === "user_denied" ? "The Facebook sign-in was cancelled, so nothing was connected." : "Facebook did not finish the sign-in, so nothing was connected."}</p>
        <Link href={back()} className="self-start text-accent hover:underline">Back to Plugins</Link>
      </div>
    );
  }
  if (error) {
    return (
      <div className="flex flex-col gap-3 border border-danger/40 p-4 text-sm">
        <p role="alert" className="text-danger">{error}</p>
        <Link href={back()} className="self-start text-accent hover:underline">Back to Plugins to try again</Link>
      </div>
    );
  }
  if (!result) return <p role="status" className="text-sm text-muted-foreground">Finishing the Facebook sign-in…</p>;

  const plugin = PLUGIN_FOR[result.purpose];
  if (result.purpose === "leads" && result.connectionId) {
    return (
      <div className="flex flex-col gap-4 border border-border p-4">
        <div>
          <h2 className="text-sm font-semibold">Facebook is connected. Now choose the Pages that send leads.</h2>
          <p className="mt-1 text-xs text-muted-foreground">
            Pages you can advertise on are ticked. Untick any you do not want, or pick only some forms. Nothing is
            received until you save.
          </p>
        </div>
        <MetaPages connectionId={result.connectionId} initial={result.pages} />
        <Link href={back(plugin)} className="self-start text-xs text-accent hover:underline">Done: back to Meta Lead Ads in Plugins</Link>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-4 border border-border p-4">
      <h2 className="text-sm font-semibold">{result.purpose === "instagram" ? "Instagram Direct" : "Facebook Messenger"}</h2>
      <MetaChannels channels={result.channels} />
      <div className="flex flex-wrap gap-3 text-xs">
        <Link href={back(plugin)} className="text-accent hover:underline">Back to Plugins</Link>
        {!held && result.channels.some((c) => c.ok) && <Link href="/inbox" className="text-accent hover:underline">Open Chats</Link>}
      </div>
    </div>
  );
}
