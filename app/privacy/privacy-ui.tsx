"use client";

import * as React from "react";
import { CheckCircle2, Loader2, MailCheck } from "lucide-react";

/** The public privacy request form and its email confirmation. No account: calls go through
 * /api/backend/public/privacy/..., which passes the visitor's address on for rate limiting. */

type Kind = { key: string; label: string };

async function post(path: string, body?: unknown): Promise<{ ok: boolean; status: number; data: Record<string, unknown> }> {
  const response = await fetch(`/api/backend/public/privacy/${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  return { ok: response.ok, status: response.status, data };
}

function errorText(data: Record<string, unknown>, fallback: string): string {
  const error = data.error as { message?: string } | undefined;
  return error?.message || fallback;
}

const field = "h-10 w-full border border-border bg-background px-3 text-[14px] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";
const button = "inline-flex h-10 w-full items-center justify-center gap-2 bg-accent px-4 text-[14px] font-medium text-accent-foreground hover:bg-accent/90 disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

export function RequestForm({ formKey, kinds }: { formKey: string; kinds: Kind[] }) {
  const [kind, setKind] = React.useState(kinds[0]?.key ?? "access");
  const [name, setName] = React.useState("");
  const [email, setEmail] = React.useState("");
  const [phone, setPhone] = React.useState("");
  const [details, setDetails] = React.useState("");
  const [website, setWebsite] = React.useState("");
  const [state, setState] = React.useState<"idle" | "sending" | "sent">("idle");
  const [problem, setProblem] = React.useState("");

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setState("sending");
    setProblem("");
    const result = await post(formKey, { kind, name: name.trim(), email: email.trim(), phone: phone.trim(), details: details.trim(), website }).catch(() => null);
    if (result?.ok) { setState("sent"); return; }
    setState("idle");
    setProblem(result ? (result.status === 429 ? "Too many requests from here. Please try again in an hour." : result.status === 422 ? "Check your name and email address." : errorText(result.data, "That did not go through. Please try again.")) : "We could not reach the server. Check your connection and try again.");
  }

  if (state === "sent") return (
    <section className="flex flex-col gap-2 border border-border bg-surface p-4">
      <MailCheck className="size-6 text-accent" aria-hidden />
      <h2 className="text-[16px] font-semibold">Check your email</h2>
      <p className="text-sm text-muted-foreground">We sent a link to {email.trim()}. Open it within 48 hours to confirm the request is yours. It is not sent to the business until you do.</p>
    </section>
  );

  return (
    <form onSubmit={(event) => void submit(event)} className="flex flex-col gap-3 border border-border bg-surface p-4 text-[14px]">
      <label className="flex flex-col gap-1">
        <span className="text-[12px] font-medium text-muted-foreground">What would you like?</span>
        <select className={field} value={kind} onChange={(e) => setKind(e.target.value)}>{kinds.map((k) => <option key={k.key} value={k.key}>{k.label}</option>)}</select>
      </label>
      <label className="flex flex-col gap-1"><span className="text-[12px] font-medium text-muted-foreground">Your name</span><input className={field} required maxLength={160} value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" /></label>
      <label className="flex flex-col gap-1"><span className="text-[12px] font-medium text-muted-foreground">Your email</span><input className={field} type="email" required maxLength={320} value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" /></label>
      <label className="flex flex-col gap-1"><span className="text-[12px] font-medium text-muted-foreground">Phone (optional; helps them find your record)</span><input className={field} type="tel" maxLength={20} value={phone} onChange={(e) => setPhone(e.target.value)} autoComplete="tel" /></label>
      <label className="flex flex-col gap-1"><span className="text-[12px] font-medium text-muted-foreground">Details (optional)</span><textarea className={`${field} h-auto min-h-24 py-2`} maxLength={4000} value={details} onChange={(e) => setDetails(e.target.value)} placeholder="What should be corrected, who your nominee is, or what went wrong" /></label>
      {/* Left empty by people; bots that fill every field are caught by it. */}
      <input type="text" name="website" tabIndex={-1} autoComplete="off" aria-hidden className="hidden" value={website} onChange={(e) => setWebsite(e.target.value)} />
      {problem && <p role="alert" className="text-[13px] text-danger">{problem}</p>}
      <button type="submit" className={button} disabled={state === "sending"}>{state === "sending" && <Loader2 className="size-4 animate-spin" aria-hidden />}Send request</button>
      <p className="text-[12px] text-muted-foreground">We use your email only to confirm and answer this request.</p>
    </form>
  );
}

export function ConfirmRequest({ token }: { token: string }) {
  const [state, setState] = React.useState<"idle" | "sending" | "done" | "failed">("idle");
  const [result, setResult] = React.useState<{ company?: string; reference?: string; kind?: string; dueOn?: string | null; message?: string }>({});

  async function confirm() {
    setState("sending");
    const answer = await post(`verify/${token}`).catch(() => null);
    if (answer?.ok) { setResult(answer.data as typeof result); setState("done"); return; }
    setResult({ message: answer ? errorText(answer.data, "This link does not work.") : "We could not reach the server. Please try again." });
    setState("failed");
  }

  if (state === "done") return (
    <section className="flex flex-col gap-2 border border-border bg-surface p-4">
      <CheckCircle2 className="size-6 text-success" aria-hidden />
      <h1 className="text-[18px] font-semibold">Request confirmed</h1>
      <p className="text-sm text-muted-foreground">{result.company || "The business"} has your request ({result.kind}, reference {result.reference}).{result.dueOn ? ` They should answer by ${new Date(`${result.dueOn}T00:00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "long", year: "numeric" })}.` : ""} Keep the reference if you write to them about it.</p>
    </section>
  );
  return (
    <section className="flex flex-col gap-3 border border-border bg-surface p-4">
      <h1 className="text-[18px] font-semibold">Confirm your privacy request</h1>
      <p className="text-sm text-muted-foreground">Press the button to confirm you sent this request. It reaches the business only after you do.</p>
      {state === "failed" && <p role="alert" className="text-[13px] text-danger">{result.message}</p>}
      <button type="button" className={button} disabled={state === "sending"} onClick={() => void confirm()}>{state === "sending" && <Loader2 className="size-4 animate-spin" aria-hidden />}Confirm my request</button>
    </section>
  );
}
