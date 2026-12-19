"use client";
import { createContext, Fragment, useContext, useEffect, useState, useSyncExternalStore } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { api, APIError, message } from "@/lib/api/client";
import type { Me } from "@/lib/api/types";
import { Button } from "@/components/ui/button";
import { toast } from "sonner";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { setStorePermissions } from "@/lib/stores/workspace-storage";
import { rememberTenant, watchTenant } from "@/lib/company/live-company";
import { scopeApiCache } from "@/lib/api/use-api";
import { TwoStepCard } from "@/components/settings/two-step-card";
import { formatSettings, setFormatSettings } from "@/lib/format";
import { wipeOffline } from "@/lib/offline/store";
import { flushBeforeLeaving, setOfflineScope } from "@/lib/offline/sync";
import { signInFor } from "@/lib/auth/sign-in-path";

const SessionContext = createContext<Me | null>(null);
/** Fired to re-read the session, e.g. after a plan change archives or restores a company. */
export const sessionChanged = "janus-session-changed";
export function useSession() {
  const value = useContext(SessionContext);
  if (!value) throw new Error("Session unavailable");
  return value;
}
/** Read once per page load: the session to paint with until /me answers. */
let firstPaint: Me | null | undefined;
/** This tab's last session, so a reload paints the app at once while /me checks it again. */
const SESSION_KEY = "janus.session.v1";
function readSessionCache(): Me | null {
  try { const text = sessionStorage.getItem(SESSION_KEY); return text ? (JSON.parse(text) as Me) : null; } catch { return null; }
}
function writeSessionCache(value: Me | null) {
  if (!value) firstPaint = null;
  try { if (value) sessionStorage.setItem(SESSION_KEY, JSON.stringify(value)); else sessionStorage.removeItem(SESSION_KEY); } catch { /* storage blocked: no instant paint */ }
}
function cachedSession() {
  if (firstPaint === undefined) {
    firstPaint = readSessionCache();
    if (firstPaint) scopeApiCache(`${firstPaint.tenant.id}:${firstPaint.user.id}`);
  }
  return firstPaint;
}
const noSubscribe = () => () => {};
export function useSignOut() {
  const router = useRouter();
  return async () => {
    // Offline changes still waiting get one short try to send; then this device keeps nothing of
    // this person's (the offline copy, the queue and the app caches go).
    await flushBeforeLeaving();
    setOfflineScope(null);
    await wipeOffline().catch(() => undefined);
    writeSessionCache(null);
    scopeApiCache(null);
    try {
      await api("/auth/logout", { method: "POST" });
      router.replace("/login");
      router.refresh();
    } catch (error) {
      if (error instanceof APIError && [401, 403].includes(error.status)) {
        router.replace("/login");
        router.refresh();
      } else toast.error(message(error));
    }
  };
}
export function SessionProvider({ children }: { children: React.ReactNode }) {
  const [fetched, setSession] = useState<Me | null>(null);
  const remembered = useSyncExternalStore(noSubscribe, cachedSession, () => null);
  const session = fetched ?? remembered;
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    api<Me>("/me")
      .then((value) => {
        if (active) {
          scopeApiCache(`${value.tenant.id}:${value.user.id}`);
          writeSessionCache(value);
          setSession(value);
          rememberTenant(value.tenant.id);
          setStorePermissions(value.permissions);
          setError("");
        }
      })
      .catch((error) => {
        if (!active) return;
        if (error instanceof APIError && error.status === 401) {
          writeSessionCache(null);
          scopeApiCache(null);
          // The session expired: the offline copy goes with it.
          setOfflineScope(null);
          void wipeOffline().catch(() => undefined).finally(() => window.location.replace(signInFor(window.location.pathname + window.location.search)));
        }
        else setError(message(error));
      });
    return () => {
      active = false;
    };
  }, [attempt]);
  useEffect(() => {
    const again = () => setAttempt((value) => value + 1);
    window.addEventListener(sessionChanged, again);
    return () => window.removeEventListener(sessionChanged, again);
  }, []);
  // Dates, money and numbers follow the company's profile. Set before the app below renders, so
  // the first paint already writes them the company's way; a new session re-renders everything.
  if (session) setFormatSettings({ locale: session.tenant.locale, timeZone: session.tenant.timezone, currency: session.tenant.currency, dateFormat: session.tenant.dateFormat });
  const formatKey = Object.values(formatSettings()).join("|");
  const tenantId = session?.tenant.id ?? null;
  useEffect(() => (tenantId ? watchTenant(tenantId) : undefined), [tenantId]);
  if (!session)
    return (
      <div className="flex min-h-dvh flex-col items-center justify-center gap-4 text-sm">
        <CuriousdevsLogo className="size-20 text-accent" loading />
        <p role="status">{error || "Opening your workspace…"}</p>
        {error && (
          <>
            <Button onClick={() => setAttempt((v) => v + 1)}>Try again</Button>
            <Link href="/login" className="text-accent">
              Back to sign in
            </Link>
          </>
        )}
      </div>
    );
  // The company requires two-step sign-in and this person has not set it up: the API refuses
  // everything else until they do, so the app shows only the set-up.
  if (session.twoStep?.required && !session.twoStep.enabled)
    return (
      <SessionContext.Provider value={session}>
        <TwoStepGate company={session.tenant.name} onDone={() => setAttempt((v) => v + 1)} />
      </SessionContext.Provider>
    );
  return (
    <SessionContext.Provider value={session}>
      {/* A change to the company's date or number style redraws the app once, in the new style. */}
      <Fragment key={formatKey}>{children}</Fragment>
    </SessionContext.Provider>
  );
}

function TwoStepGate({ company, onDone }: { company: string; onDone: () => void }) {
  const signOut = useSignOut();
  return (
    <div className="flex min-h-dvh flex-col items-center justify-center gap-5 bg-background px-4 py-10">
      <div className="flex w-full max-w-2xl flex-col gap-4">
        <div className="flex flex-col gap-2">
          <CuriousdevsLogo className="size-12 text-accent" />
          <h1 className="text-xl font-semibold tracking-tight">Set up two-step sign-in to carry on</h1>
          <p className="text-sm text-muted-foreground">{company} asks everyone to sign in with a code from their phone as well as their password. It takes about a minute.</p>
        </div>
        <TwoStepCard onEnabled={onDone} />
        <div className="flex justify-end">
          <Button variant="ghost" onClick={() => void signOut()}>Sign out</Button>
        </div>
      </div>
    </div>
  );
}
