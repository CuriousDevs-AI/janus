"use client";
import { createContext, Fragment, useContext, useEffect, useState, useSyncExternalStore } from "react";
import Link from "next/link";
import { accessEnded, api, APIError, message } from "@/lib/api/client";
import type { Me } from "@/lib/api/types";
import { Button } from "@/components/ui/button";
import { toast } from "sonner";
import { CuriousdevsLogo } from "@/components/shared/curiousdevs-logo";
import { paintStoresFor, setStorePermissions } from "@/lib/stores/workspace-storage";
import { openHrOffline } from "@/lib/stores/hr-browser";
import { ownerOf, rememberSession, watchSession } from "@/lib/company/live-company";
import { scopeApiCache } from "@/lib/api/use-api";
import { TwoStepCard } from "@/components/settings/two-step-card";
import { formatSettings, setFormatSettings } from "@/lib/format";
import { leaveBrowser, workLeft } from "@/lib/auth/leave-browser";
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
    if (firstPaint) {
      scopeApiCache(`${firstPaint.tenant.id}:${firstPaint.user.id}`);
      paintStoresFor(firstPaint.permissions, ownerOf(firstPaint));
    }
  }
  return firstPaint;
}
/** How long to wait for the session before opening the stores as this tab's last known person. */
const SLOW_MS = 4000;
/** How often to ask again while Janus cannot be reached. */
const RETRY_MS = 15_000;
const noSubscribe = () => () => {};
export function useSignOut() {
  return async () => {
    // Work still waiting gets one short try to send. What is left would go with the sign-out, so the person decides.
    if ((await workLeft()) && !window.confirm("Some of your changes have not reached Janus yet and are only in this browser. If you sign out now, they are lost.\n\nSign out anyway? Choose Cancel to stay signed in and keep them.")) return;
    try {
      await api("/auth/logout", { method: "POST" });
    } catch (error) {
      if (!(error instanceof APIError && [401, 403].includes(error.status))) {
        toast.error(message(error));
        return;
      }
    }
    writeSessionCache(null);
    scopeApiCache(null);
    await leaveBrowser();
    // A full load, so nothing of this person's stays in the page's memory either.
    window.location.replace("/login");
  };
}
export function SessionProvider({ children }: { children: React.ReactNode }) {
  const [fetched, setSession] = useState<Me | null>(null);
  const remembered = useSyncExternalStore(noSubscribe, cachedSession, () => null);
  const session = fetched ?? remembered;
  const [error, setError] = useState("");
  // Their access to this company was ended while it was open.
  const [ended, setEnded] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const again = () => setAttempt((value) => value + 1);
    // Janus cannot be reached: a reloaded tab works on as its last known person until it can.
    const workOffline = () => {
      const known = readSessionCache();
      if (!known) return;
      setStorePermissions(known.permissions, ownerOf(known), true);
      openHrOffline(ownerOf(known));
    };
    const slow = setTimeout(workOffline, SLOW_MS);
    api<Me>("/me")
      .then((value) => {
        if (active) {
          scopeApiCache(`${value.tenant.id}:${value.user.id}`);
          writeSessionCache(value);
          const moved = rememberSession(value.tenant.id, ownerOf(value), value.tenants.length === 1);
          if (moved || setStorePermissions(value.permissions, ownerOf(value))) {
            window.location.reload();
            return;
          }
          setSession(value);
          setError("");
        }
      })
      .catch((error) => {
        if (!active) return;
        if (error instanceof APIError && error.status === 401) {
          writeSessionCache(null);
          scopeApiCache(null);
          // The session expired: what the browser kept goes with it, but for work not sent yet.
          void leaveBrowser(true).finally(() => window.location.replace(signInFor(window.location.pathname + window.location.search)));
        }
        else if (error instanceof APIError && error.code === "membership_inactive") setEnded(true);
        else {
          setError(message(error));
          if (!(error instanceof APIError) || (error.status > 0 && error.status < 500)) return;
          workOffline();
          retry = setTimeout(again, RETRY_MS);
          window.addEventListener("online", again, { once: true });
        }
      })
      .finally(() => clearTimeout(slow));
    return () => {
      active = false;
      clearTimeout(slow);
      clearTimeout(retry);
      window.removeEventListener("online", again);
    };
  }, [attempt]);
  useEffect(() => {
    const again = () => setAttempt((value) => value + 1);
    window.addEventListener(sessionChanged, again);
    return () => window.removeEventListener(sessionChanged, again);
  }, []);
  // Any request refused this way asks /me once more, so a mistaken answer never shuts anyone out.
  useEffect(() => {
    if (ended) return;
    let asked = false;
    const again = () => { if (!asked) { asked = true; setAttempt((value) => value + 1); } };
    window.addEventListener(accessEnded, again);
    return () => window.removeEventListener(accessEnded, again);
  }, [ended, attempt]);
  // Dates, money and numbers follow the company's profile. Set before the app below renders, so
  // the first paint already writes them the company's way; a new session re-renders everything.
  if (session) setFormatSettings({ locale: session.tenant.locale, timeZone: session.tenant.timezone, currency: session.tenant.currency, dateFormat: session.tenant.dateFormat });
  const formatKey = Object.values(formatSettings()).join("|");
  const tenantId = session?.tenant.id ?? null;
  const owner = session && ownerOf(session);
  useEffect(() => (tenantId && owner ? watchSession(tenantId, owner) : undefined), [tenantId, owner]);
  if (ended) return <AccessEnded company={session?.tenant.name} others={session?.tenants.some((item) => item.id !== session.tenant.id && item.status === "active") ?? false} />;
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

/** One plain page when the company ended this person's access, in place of a screen of errors. */
function AccessEnded({ company, others }: { company?: string; others: boolean }) {
  const signOut = useSignOut();
  return (
    <div className="flex min-h-dvh flex-col items-center justify-center bg-background px-4 py-10">
      <div className="flex w-full max-w-md flex-col gap-4">
        <CuriousdevsLogo className="size-12 text-accent" />
        <h1 className="text-xl font-semibold tracking-tight">You no longer have access to {company ?? "this company"}</h1>
        <p className="text-sm text-muted-foreground">
          An administrator switched off your access. Your work stays with the company. If this is a mistake, ask the Owner or an administrator to switch it on again.
          {others ? " Your other companies are not affected: sign in again to open them." : ""}
        </p>
        <div><Button onClick={() => void signOut()}>{others ? "Sign in again" : "Sign out"}</Button></div>
      </div>
    </div>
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
