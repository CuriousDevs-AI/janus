"use client";
/**
 * Where Google and Typeform send the admin back after signing in (the redirect URI registered
 * with them: <frontend>/plugins/connect/google and /plugins/connect/typeform). The code and
 * state go to Janus as the signed-in person; Janus checks the state was theirs.
 */
import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { api, message } from "@/lib/api/client";
import { PageHeader } from "@/components/shared/page-header";

const NAMES: Record<string, string> = { google: "Google", typeform: "Typeform" };

export default function ConnectReturnPage() {
  const { provider } = useParams<{ provider: string }>();
  const params = useSearchParams();
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const sent = useRef(false);
  const name = NAMES[provider] ?? "the provider";
  const code = params.get("code");
  const state = params.get("state");
  const refused = params.get("error");
  const early = !(provider in NAMES)
    ? "This sign-in link is not one Janus made."
    : refused || !code || !state
      ? refused === "access_denied"
        ? `You did not allow Janus in ${name}. Nothing was connected.`
        : `${name} did not finish the sign-in. Start again from Plugins.`
      : null;

  useEffect(() => {
    // A sign-in code works once: never send it twice (React may run effects twice in development).
    if (early || sent.current) return;
    sent.current = true;
    api<{ connectionId: string; plugin: string }>(`/plugins/${provider}/finish`, { method: "POST", body: JSON.stringify({ code, state }) })
      .then((done) => router.replace(`/plugins?workspace=business&plugin=${encodeURIComponent(done.plugin)}&setup=${encodeURIComponent(done.connectionId)}`))
      .catch((e) => setError(message(e)));
  }, [early, code, state, provider, router]);
  const shown = early ?? error;

  return (
    <div className="flex h-full flex-col">
      <PageHeader title={`Connecting ${name}`} description="One moment while Janus finishes the sign-in." />
      <div className="px-4 sm:px-6">
        {shown ? (
          <div className="flex flex-col gap-2 border border-border bg-surface-2 p-3 text-sm">
            <p role="alert">{shown}</p>
            <Link href="/plugins?workspace=business" className="self-start text-accent hover:underline">Back to Plugins</Link>
          </div>
        ) : (
          <p role="status" className="text-sm text-muted-foreground">Finishing the sign-in with {name}…</p>
        )}
      </div>
    </div>
  );
}
