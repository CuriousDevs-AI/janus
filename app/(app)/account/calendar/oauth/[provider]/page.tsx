"use client";
import { Suspense, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { api, message } from "@/lib/api/client";
import { PageHeader } from "@/components/shared/page-header";

const NAMES: Record<string, string> = { google: "Google Calendar", microsoft: "Outlook / Microsoft 365" };
const BACK = "/account?tab=calendar";

/**
 * Where Google or Microsoft sends a person back after allowing Janus to use their calendar. The
 * code and the signed state go to the API once (a code works only once), then back to My account.
 */
export default function CalendarSignInReturn() {
  return (
    <Suspense fallback={<p role="status" className="p-6 text-sm text-muted-foreground">Finishing the sign-in…</p>}>
      <Finish />
    </Suspense>
  );
}

function Finish() {
  const { provider } = useParams<{ provider: string }>();
  const params = useSearchParams();
  const router = useRouter();
  const sent = useRef(false);
  const [failed, setFailed] = useState("");
  const name = NAMES[provider] ?? "your calendar";
  const code = params.get("code");
  const state = params.get("state");
  const error = params.get("error");
  const refused = error || !code || !state
    ? error === "access_denied" || error === "consent_required"
      ? "The sign-in was cancelled or not allowed. If your organisation needs an admin's approval for Janus, ask your IT admin, then try again."
      : `${name} did not finish the sign-in. Try again from My account.`
    : "";
  const problem = refused || failed;

  useEffect(() => {
    if (sent.current || refused || !code || !state || !(provider in NAMES)) return;
    sent.current = true;
    api(`/me/calendar/oauth/${provider}/finish`, { method: "POST", body: JSON.stringify({ code, state }) })
      .then(() => router.replace(BACK))
      .catch((err) => setFailed(message(err)));
  }, [code, provider, refused, router, state]);

  return (
    <div className="flex flex-col">
      <PageHeader title={`Connecting ${name}`} description="Janus is saving the sign-in for your calendar." />
      <div className="px-4 sm:px-6">
        {problem ? (
          <div role="alert" className="flex flex-col gap-2 border border-danger/40 p-3 text-sm">
            <p>{problem}</p>
            <Link href={BACK} className="text-accent hover:underline">Back to My account → Calendar</Link>
          </div>
        ) : (
          <p role="status" className="text-sm text-muted-foreground">Finishing the sign-in…</p>
        )}
      </div>
    </div>
  );
}
