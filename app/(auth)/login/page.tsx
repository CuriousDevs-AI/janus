"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { toast } from "sonner";
import { ArrowRight, KeyRound, LockKeyhole, Mail } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PasswordInput } from "@/components/ui/password-input";
import { api, APIError, message } from "@/lib/api/client";
import { hasWorkLeft } from "@/lib/auth/leave-browser";
import { afterSignIn as afterSignInTo, SSO_BROWSER_KEY, SSO_NEXT_KEY } from "@/lib/auth/after-sign-in";

const schema = z.object({
  // An email, or the username chosen at signup. The preview's accounts sign in by email only.
  email: z.string().trim().min(3, "Enter your email or name"),
  password: z.string().min(1, "Password is required"),
});
type FormValues = z.infer<typeof schema>;

export default function LoginPage() {
  const router = useRouter();
  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<FormValues>({
    resolver: zodResolver(schema),
    defaultValues: { email: "", password: "" },
  });

  // Work from a session that ended by itself waits here for its person.
  const [waiting, setWaiting] = React.useState(false);
  React.useEffect(() => { void hasWorkLeft().then(setWaiting, () => undefined); }, []);

  // Set when the password was right and the account uses two-step sign-in.
  const [challenge, setChallenge] = React.useState<string | null>(null);
  const [code, setCode] = React.useState("");
  const [checking, setChecking] = React.useState(false);

  async function onSubmit(values: FormValues) {
    try {
      const result = await api<{ two_step_required?: boolean; challenge?: string }>("/auth/login", {
        method: "POST",
        body: JSON.stringify(values),
      });
      if (result?.two_step_required && result.challenge) {
        setChallenge(result.challenge);
        return;
      }
      await afterSignIn();
    } catch (error) {
      toast.error(message(error));
    }
  }

  async function submitCode(event: React.FormEvent) {
    event.preventDefault();
    if (!challenge || !code.trim()) return;
    setChecking(true);
    try {
      await api("/auth/two-step", { method: "POST", body: JSON.stringify({ challenge, code: code.trim() }) });
      await afterSignIn();
    } catch (error) {
      toast.error(message(error));
      // An expired challenge means starting again from the password.
      if (error instanceof APIError && error.code === "challenge_expired") { setChallenge(null); setCode(""); }
    } finally {
      setChecking(false);
    }
  }

  // The page opened before signing in (`/login?next=/leads/12`): read when it is needed, so the
  // page needs no Suspense boundary for search params.
  const asked = () => new URLSearchParams(window.location.search).get("next");

  async function afterSignIn() {
    await afterSignInTo((href) => router.replace(href), asked());
  }

  // "Continue with SSO": the work email finds the company by its verified domain, and the browser
  // goes to that company's identity provider. A random key stays in this tab to finish with.
  const [ssoMode, setSsoMode] = React.useState(false);
  const [ssoEmail, setSsoEmail] = React.useState("");
  const [ssoBusy, setSsoBusy] = React.useState(false);
  async function startSso(event: React.FormEvent) {
    event.preventDefault();
    if (!ssoEmail.includes("@")) { toast.error("Enter your work email address."); return; }
    setSsoBusy(true);
    try {
      const bytes = crypto.getRandomValues(new Uint8Array(32));
      const browserKey = btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
      sessionStorage.setItem(SSO_BROWSER_KEY, browserKey);
      const next = asked();
      if (next) sessionStorage.setItem(SSO_NEXT_KEY, next);
      else sessionStorage.removeItem(SSO_NEXT_KEY);
      const result = await api<{ redirectUrl: string }>("/auth/sso/start", { method: "POST", body: JSON.stringify({ email: ssoEmail.trim(), browserKey }) });
      window.location.assign(result.redirectUrl);
    } catch (error) {
      toast.error(message(error));
      setSsoBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-6 border border-border bg-surface p-6 shadow-sm sm:p-8">
      <div className="flex flex-col gap-1.5">
        <h1 className="text-[24px] font-semibold leading-tight tracking-tight text-foreground">
          {challenge ? "One more step" : ssoMode ? "Sign in with SSO" : "Welcome back"}
        </h1>
        <p className="text-[13px] text-muted-foreground">
          {challenge ? "Enter the 6-digit code from your authenticator app." : ssoMode ? "Use your work email. Your company must have set up single sign-on in Janus." : "Sign in to your Janus workspace."}
        </p>
      </div>

      {waiting && (
        <p role="status" className="border border-warning/30 bg-warning-muted p-3 text-[12px] text-warning">
          Some changes made here have not reached Janus yet. Sign in with the same account to save them. Signing in with another account removes them.
        </p>
      )}

      {challenge ? (
        <form onSubmit={submitCode} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="code">Code from your authenticator app</Label>
            <Input
              id="code"
              autoFocus
              autoComplete="one-time-code"
              inputMode="text"
              placeholder="123456"
              value={code}
              onChange={(event) => setCode(event.target.value)}
            />
            <p className="text-[11px] text-muted-foreground">
              Lost your phone? Enter one of your recovery codes instead (like ABCD-2345).
            </p>
          </div>
          <Button type="submit" className="mt-1 w-full" disabled={checking || !code.trim()}>
            {checking ? "Checking…" : "Sign in"}
            {!checking && <ArrowRight className="size-3.5" />}
          </Button>
          <Button type="button" variant="ghost" onClick={() => { setChallenge(null); setCode(""); }}>
            Use a different account
          </Button>
        </form>
      ) : ssoMode ? (
        <form onSubmit={startSso} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="sso-email">Work email</Label>
            <Input id="sso-email" type="email" autoFocus autoComplete="email" placeholder="you@yourcompany.in" value={ssoEmail} onChange={(event) => setSsoEmail(event.target.value)} />
            <p className="text-[11px] text-muted-foreground">Your company&apos;s Google Workspace, Microsoft or SAML sign-in opens next.</p>
          </div>
          <Button type="submit" size="lg" className="mt-1 w-full" disabled={ssoBusy || !ssoEmail.trim()}>
            {ssoBusy ? "Opening your company's sign-in…" : "Continue"}
            {!ssoBusy && <ArrowRight className="size-3.5" />}
          </Button>
          <Button type="button" variant="ghost" onClick={() => setSsoMode(false)}>Sign in with a password instead</Button>
        </form>
      ) : (
      <form onSubmit={handleSubmit(onSubmit)} className="flex flex-col gap-4">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="email">Email or username</Label>
          <div className="relative">
            <Mail className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input
              id="email"
              autoComplete="username"
              placeholder="you@company.com or your username"
              className="h-10 border-border pl-10"
              {...register("email")}
            />
          </div>
          {errors.email && (
            <p className="text-[11px] text-danger">{errors.email.message}</p>
          )}
        </div>
        <div className="flex flex-col gap-1.5">
          <div className="flex items-center justify-between">
            <Label htmlFor="password">Password</Label>
            <Link
              href="/forgot-password"
              className="text-[11px] text-accent hover:underline"
            >
              Forgot password?
            </Link>
          </div>
          <div className="relative">
            <LockKeyhole className="pointer-events-none absolute left-3 top-1/2 z-10 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <PasswordInput
              id="password"
              autoComplete="current-password"
              placeholder="Your password"
              className="h-10 border-border pl-10"
              {...register("password")}
            />
          </div>
          {errors.password && (
            <p className="text-[11px] text-danger">{errors.password.message}</p>
          )}
        </div>

        <Button type="submit" size="lg" className="mt-1 h-10 w-full" disabled={isSubmitting}>
          {isSubmitting ? "Signing in…" : "Sign in"}
          {!isSubmitting && <ArrowRight className="size-3.5" />}
        </Button>
        <Button type="button" variant="secondary" className="h-10 w-full" onClick={() => setSsoMode(true)}>
          <KeyRound className="size-3.5" />Continue with SSO
        </Button>
      </form>
      )}

      <div className="flex items-center gap-3 text-[11px] font-medium text-muted-foreground" aria-hidden>
        <span className="h-px flex-1 bg-border" />OR<span className="h-px flex-1 bg-border" />
      </div>
      <p className="text-center text-[13px] text-muted-foreground">
        Don&apos;t have a workspace?{" "}
        <Link href="/signup" className="text-accent hover:underline">
          Create account
        </Link>
      </p>
    </div>
  );
}
