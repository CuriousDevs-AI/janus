"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { toast } from "sonner";
import { ArrowRight, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, APIError, message } from "@/lib/api/client";
import { afterSignIn, SSO_BROWSER_KEY, SSO_NEXT_KEY } from "@/lib/auth/after-sign-in";

/**
 * Where the company's identity provider sends the browser back: Google and Microsoft with a code,
 * a SAML IdP through the ACS (already checked). Finishes signing in with the key this tab kept,
 * then asks for the two-step code when the account uses one, as a password sign-in would.
 */
export default function Page() {
  return <React.Suspense fallback={<p className="text-sm text-muted-foreground">Signing you in…</p>}><Finish /></React.Suspense>;
}

function Finish() {
  const params = useSearchParams();
  const router = useRouter();
  const [problem, setProblem] = React.useState<string | null>(null);
  const [challenge, setChallenge] = React.useState<string | null>(null);
  const [code, setCode] = React.useState("");
  const [checking, setChecking] = React.useState(false);
  const started = React.useRef(false);
  // The page asked for before the sign-in started (kept by the sign-in page).
  const next = React.useRef<string | null>(null);

  React.useEffect(() => {
    if (started.current) return;
    started.current = true;
    const error = params.get("error_description") || params.get("error");
    const state = params.get("state");
    let browserKey: string | null = null;
    try { browserKey = sessionStorage.getItem(SSO_BROWSER_KEY); } catch { browserKey = null; }
    try { next.current = sessionStorage.getItem(SSO_NEXT_KEY); sessionStorage.removeItem(SSO_NEXT_KEY); } catch { next.current = null; }
    const fail = (text: string) => queueMicrotask(() => setProblem(text));
    if (error) return fail(error === "access_denied" ? "The sign-in was cancelled at your identity provider." : error);
    if (!state) return fail("This page needs a sign-in to finish. Start again from the sign-in page.");
    if (!browserKey) return fail("This sign-in was started in another browser or tab. Start again here.");
    api<{ two_step_required?: boolean; challenge?: string }>("/auth/sso/finish", {
      method: "POST",
      body: JSON.stringify({ state, browserKey, code: params.get("code") || undefined }),
    })
      .then(async (result) => {
        try { sessionStorage.removeItem(SSO_BROWSER_KEY); } catch { /* nothing kept */ }
        if (result?.two_step_required && result.challenge) { setChallenge(result.challenge); return; }
        await afterSignIn((href) => router.replace(href), next.current);
      })
      .catch((reason) => setProblem(message(reason)));
  }, [params, router]);

  async function submitCode(event: React.FormEvent) {
    event.preventDefault();
    if (!challenge || !code.trim()) return;
    setChecking(true);
    try {
      await api("/auth/two-step", { method: "POST", body: JSON.stringify({ challenge, code: code.trim() }) });
      await afterSignIn((href) => router.replace(href), next.current);
    } catch (error) {
      toast.error(message(error));
      if (error instanceof APIError && error.code === "challenge_expired") { setChallenge(null); setProblem("That sign-in has expired. Start again."); }
    } finally {
      setChecking(false);
    }
  }

  return (
    <div className="flex flex-col gap-6 border border-border bg-surface p-6 shadow-sm sm:p-8">
      <div className="flex flex-col gap-1.5">
        <h1 className="text-[24px] font-semibold leading-tight tracking-tight text-foreground">
          {problem ? "Could not sign you in" : challenge ? "One more step" : "Signing you in"}
        </h1>
        <p className="text-[13px] text-muted-foreground">
          {problem ?? (challenge ? "Your company's sign-in worked. Enter the 6-digit code from your authenticator app." : "Checking your company's sign-in…")}
        </p>
      </div>
      {problem ? (
        <Button asChild className="w-full"><Link href="/login">Back to sign-in</Link></Button>
      ) : challenge ? (
        <form onSubmit={submitCode} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="code">Code from your authenticator app</Label>
            <Input id="code" autoFocus autoComplete="one-time-code" placeholder="123456" value={code} onChange={(event) => setCode(event.target.value)} />
            <p className="text-[11px] text-muted-foreground">Lost your phone? Enter one of your recovery codes instead (like ABCD-2345).</p>
          </div>
          <Button type="submit" className="w-full" disabled={checking || !code.trim()}>
            {checking ? "Checking…" : "Sign in"}
            {!checking && <ArrowRight className="size-3.5" />}
          </Button>
        </form>
      ) : (
        <p className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" aria-hidden />One moment.</p>
      )}
    </div>
  );
}
